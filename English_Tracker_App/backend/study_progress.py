"""Local practice recommendations, review cards and reading positions."""
from datetime import datetime, timedelta
import hashlib
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from database import get_db
from models import PracticeEntry, ReadingPosition, StudyCard, TutorPractice
from practice import WIB
from settings import BACKEND_DIR


router = APIRouter(prefix="/api/study-progress")
DB = Annotated[Session, Depends(get_db)]
Book = Literal["anderson", "siddiqi"]
BOOKS = json.loads((BACKEND_DIR / "learning_books.json").read_text())
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class Position(BaseModel):
    book: Book
    page: int = Field(ge=1)

    @model_validator(mode="after")
    def check_page(self):
        if self.page > BOOKS[self.book]["pages"]:
            raise ValueError("Page outside this book.")
        return self


class Card(BaseModel):
    kind: Literal["Grammar", "Vocabulary", "Reading"]
    original: Note
    improved: Note
    position: Position | None = None

    @model_validator(mode="after")
    def check_reference(self):
        if (self.kind == "Reading") != bool(self.position):
            raise ValueError("Add a book and page for reading notes only.")
        return self


def store_card(db, item):
    today = datetime.now(WIB).date().isoformat()
    book = item.position.book if item.position else None
    page = item.position.page if item.position else None
    fields = [item.kind, book, page, " ".join(item.original.casefold().split())]
    identity = hashlib.sha256(json.dumps(fields).encode()).hexdigest()
    stmt = insert(StudyCard).values(
        identity=identity, kind=item.kind, book=book, page=page,
        original=item.original, improved=item.improved, streak=0, occurrences=1,
        version=1, due=today,
    )
    db.execute(stmt.on_conflict_do_update(
        index_elements=[StudyCard.identity],
        set_={"improved": item.improved, "occurrences": StudyCard.occurrences + 1,
              "due": today, "streak": 0, "version": StudyCard.version + 1},
    ))


def bank_voice_feedback(db, result, selected):
    # Runs only inside the confirmed, idempotent Journal transaction.
    for correction in result.grammar_corrections:
        if correction.original.strip() and correction.correction.strip():
            store_card(db, Card(kind="Grammar", original=correction.original, improved=correction.correction))
    for index in set(selected):
        word = result.vocabulary[index]
        store_card(db, Card(kind="Vocabulary", original=word.term, improved=word.definition))


@router.post("/cards")
def add_card(data: Card, db: DB):
    store_card(db, data)
    db.commit()
    return {"saved": True}


class Recall(BaseModel):
    remembered: bool
    version: int = Field(ge=1)


@router.put("/cards/{card_id}")
def recall(card_id: int, data: Recall, db: DB):
    card = db.get(StudyCard, card_id)
    if not card:
        raise HTTPException(404, "Card unavailable.")
    today = datetime.now(WIB).date()
    streak = card.streak + 1 if data.remembered else 0
    due = today + timedelta(days=(1, 3, 7, 14, 30)[min(streak, 4)])
    change = db.execute(update(StudyCard).where(
        StudyCard.id == card_id, StudyCard.version == data.version, StudyCard.due <= today.isoformat()
    ).values(streak=streak, due=due.isoformat(), version=data.version + 1))
    if change.rowcount != 1:
        raise HTTPException(409, "This card has changed or was reviewed today. Reopen progress.")
    db.commit()
    return {"due": due}


@router.put("/reading")
def save_position(data: Position, db: DB):
    values = {"page": data.page, "updated_at": datetime.now(WIB).isoformat(timespec="seconds")}
    db.execute(insert(ReadingPosition).values(book=data.book, **values)
               .on_conflict_do_update(index_elements=[ReadingPosition.book], set_=values))
    db.commit()
    return {"page": data.page}


@router.get("/reading")
def reading(db: DB):
    return {p.book: p.page for p in db.scalars(select(ReadingPosition))}


@router.get("")
def progress(db: DB):
    today = datetime.now(WIB).date()
    cards = db.scalars(select(StudyCard).order_by(
        (StudyCard.due <= today.isoformat()).desc(), StudyCard.streak,
        StudyCard.occurrences.desc(), StudyCard.due, StudyCard.id.desc()
    )).all()
    counts = dict(db.execute(select(PracticeEntry.skill, func.count()).where(
        PracticeEntry.status == "completed",
        PracticeEntry.updated_at >= (today - timedelta(days=6)).isoformat(),
    ).group_by(PracticeEntry.skill)).all())
    skill = min(("Speaking", "Writing"), key=lambda name: counts.get(name, 0))
    speech = db.execute(select(PracticeEntry.id, PracticeEntry.topic_id, PracticeEntry.updated_at,
                               PracticeEntry.prompt).where(
        PracticeEntry.skill == "Speaking", PracticeEntry.status == "completed"
    ).order_by(PracticeEntry.updated_at.desc()).limit(100))
    return {
        "today": today, "counts": counts, "skill": skill, "positions": reading(db),
        "cards": [{key: getattr(c, key) for key in (
            "id", "kind", "original", "improved", "book", "page", "occurrences", "streak", "due", "version"
        )} for c in cards],
        "speaking": [{"id": row.id, "topic": row.topic_id, "date": row.updated_at,
                      "prompt": row.prompt[:100]} for row in speech],
    }


@router.get("/speaking/{entry_id}")
def answer(entry_id: str, db: DB):
    entry = db.get(PracticeEntry, entry_id)
    if not entry or entry.skill != "Speaking" or entry.status != "completed":
        raise HTTPException(404, "Completed speaking response unavailable.")
    tutor = db.get(TutorPractice, entry_id)
    recordings = [i + 1 for i, digest in enumerate(tutor.audio_hashes) if digest] if tutor else []
    return {"id": entry.id, "prompt": entry.prompt, "original": entry.content,
            "revision": entry.revision, "feedback": entry.feedback, "recordings": recordings}
