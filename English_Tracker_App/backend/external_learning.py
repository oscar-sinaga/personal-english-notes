"""Prepare a Voice session and confirm a structured report in the local journal."""

from collections import Counter
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from functools import lru_cache
import hashlib
import io
import csv
import json
import re
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictBool, StringConstraints, ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from database import get_db
import learning_drive
from models import (ExternalLearningSession, LearningDriveSync, ModuleProgress, PracticeEntry,
                    SavedInteraction, StudySession, TutorPractice, Vocabulary)
from practice import ENTRY_FIELDS, PracticeFilter, PracticeInput, csv_cell, filtered_entries, write_practice, WIB
from settings import BACKEND_DIR, book_path
from study_progress import bank_voice_feedback

router = APIRouter(prefix="/api/external-learning")
DB = Annotated[Session, Depends(get_db)]
LIMIT = 262_144
Text = Annotated[str, StringConstraints(max_length=4_000, strip_whitespace=True)]
Short = Annotated[str, StringConstraints(max_length=500, strip_whitespace=True)]
DriveId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
METHODOLOGY = """# Learning Methodology

1. Read an Anderson or Siddiqi passage and explain the concept in your own words.
2. Reuse that context in ChatGPT Voice. Ask one question at a time and use synthetic cases.
3. Review credit risk reasoning separately from grammar, vocabulary, and clarity.
4. Confirm original answers and corrections in English Notes. Log only actual, uncounted minutes.
5. Review the concepts flagged in previous attempts before moving to the next syllabus topic.

English Notes on Tencent is the authoritative journal. Drive exchanges copies of context, session reports and backup exports.
"""


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Reading(StrictModel):
    book: Literal["anderson", "siddiqi"]
    pdf_page: Annotated[StrictInt, Field(ge=1, le=10_000)] | None = None
    chapter: Short | None = None
    printed_page: Short | None = None
    excerpt: Text | None = None
    explanation: Text | None = None
    explain_it_back: Text | None = None


class Reference(StrictModel):
    book: Literal["anderson", "siddiqi"]
    title: Short | None = None
    edition: Short | None = None
    chapter: Short | None = None
    pdf_page: Annotated[StrictInt, Field(ge=1, le=10_000)] | None = None
    printed_page: Short | None = None
    excerpt: Text | None = None


class Prepare(StrictModel):
    session_id: UUID
    topic: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
    objective: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    difficulty: Literal["beginner", "intermediate", "advanced"]
    reading: Reading | None = None
    include_history: StrictBool = True


class QuestionAnswer(StrictModel):
    question: Text | None = None
    original_answer: Text | None = None
    technical_feedback: Text | None = None
    technical_assessment: Literal["demonstrated", "partial", "needs_review", "discussed"] | None = None
    english_feedback: Text | None = None
    corrected_answer: Text | None = None
    transcript_uncertain: StrictBool | None = None


class Grammar(StrictModel):
    original: Short
    correction: Short
    explanation: Text | None = None


class Word(StrictModel):
    term: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    definition: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1_200)]


class Result(StrictModel):
    schema_version: Literal["1.0"]
    session_id: UUID
    provider: Literal["ChatGPT"]
    mode: Literal["voice"]
    topic: Short | None = None
    source_references: list[Reference] = Field(default_factory=list, max_length=1)
    started_at: datetime | None = None
    duration_minutes: Annotated[StrictInt, Field(ge=1, le=720)] | None = None
    learning_objective: Short | None = None
    questions_and_answers: list[QuestionAnswer] = Field(default_factory=list, max_length=30)
    technical_misconceptions: list[Short] = Field(default_factory=list, max_length=30)
    grammar_corrections: list[Grammar] = Field(default_factory=list, max_length=30)
    speaking_observations: list[Short] = Field(default_factory=list, max_length=30)
    vocabulary: list[Word] = Field(default_factory=list, max_length=30)
    review_topics: list[Short] = Field(default_factory=list, max_length=20)
    next_learning_objective: Short | None = None
    session_summary: Text | None = None


class ReportText(StrictModel):
    text: Annotated[str, StringConstraints(min_length=1, max_length=LIMIT)]


class DriveFile(StrictModel):
    file_id: DriveId
    version: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]


class Confirm(StrictModel):
    result: Result
    drive_file: DriveFile | None = None
    confirmed_minutes: Annotated[StrictInt, Field(ge=1, le=720)] | None = None
    timer_session_id: Annotated[StrictInt, Field(gt=0)] | None = None
    vocabulary_indices: list[Annotated[StrictInt, Field(ge=0, lt=30)]] = Field(default_factory=list, max_length=30)
    schedule_review: StrictBool = True


def now():
    return datetime.now(WIB)


def timestamp():
    return now().isoformat(timespec="seconds")


@lru_cache(maxsize=1)
def syllabus():
    image_path = BACKEND_DIR / "syllabus.json"
    return json.loads((image_path if image_path.exists()
                       else BACKEND_DIR.parent / "frontend/src/syllabus.json").read_text())


@lru_cache(maxsize=1)
def books():
    return json.loads((BACKEND_DIR / "learning_books.json").read_text())


@lru_cache(maxsize=8)
def pdf_hash(path, size, mtime_ns):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def catalog_reference(reading):
    if reading is None:
        return None
    metadata = books()[reading.book]
    path = book_path(reading.book)
    verified = False
    if path is not None:
        stat = path.stat()
        verified = pdf_hash(path, stat.st_size, stat.st_mtime_ns) == metadata["sha256"]
    chapter, printed_page = reading.chapter, reading.printed_page
    if verified and reading.pdf_page is not None:
        if reading.pdf_page > metadata["pages"]:
            raise HTTPException(422, "The selected PDF page is outside this book.")
        chapters = [title for page, title in metadata["chapters"] if page <= reading.pdf_page]
        chapter = chapter or (chapters[-1] if chapters else None)
        printed_page = printed_page or next((str(label + reading.pdf_page - first)
            for first, last, label in metadata["printed_page_ranges"] if first <= reading.pdf_page <= last), None)
    return Reference(book=reading.book, title=metadata["title"] if verified else reading.book.title(),
                     edition=metadata["edition"] if verified else None,
                     chapter=chapter, pdf_page=reading.pdf_page, printed_page=printed_page, excerpt=reading.excerpt)


def source_label(reference):
    if not reference:
        return ""
    parts = [reference.get("title") or reference["book"].title(), reference.get("edition"),
             reference.get("chapter"), f"PDF page {reference['pdf_page']}" if reference.get("pdf_page") else None,
             f"Printed page {reference['printed_page']}" if reference.get("printed_page") else None]
    return " · ".join(part for part in parts if part)


def due_reviews(db, topic=None):
    due = now().date().isoformat() + "T23:59:59+07:00"
    rows = db.execute(select(TutorPractice, PracticeEntry.topic_id).join(
        PracticeEntry, PracticeEntry.id == TutorPractice.entry_id
    ).where(TutorPractice.due_at <= due, PracticeEntry.context == "Study")
        .order_by((PracticeEntry.topic_id != topic) if topic else TutorPractice.due_at,
                  TutorPractice.due_at).limit(8))
    return [{"topic": topic_id, "question": row.lesson["lesson"]["question"], "due_at": row.due_at}
            for row, topic_id in rows]


def grammar_changes(db, entries):
    """Match explicit Grammar checks to their saved Study answers."""
    answers = {entry.content for entry in entries if entry.skill == "Writing" and len(entry.content) <= 4000}
    if not answers:
        return {}
    rows = db.scalars(select(SavedInteraction).where(
        SavedInteraction.interaction_type == "Grammar", SavedInteraction.input_text.in_(answers),
    ).order_by(SavedInteraction.id.desc()).limit(100))
    changes = {}
    for row in rows:
        if row.input_text in changes:
            continue
        try:
            corrected = json.loads(row.response_text)["corrected"]
        except (ValueError, KeyError, TypeError):
            continue
        if not isinstance(corrected, str):
            continue
        original_words = row.input_text.split()
        corrected_words = corrected[:6000].split()
        differences = SequenceMatcher(None, original_words, corrected_words).get_opcodes()
        changes[row.input_text] = [" ".join(original_words[start:end]) + " → " +
            " ".join(corrected_words[new_start:new_end])
            for kind, start, end, new_start, new_end in differences
            if kind == "replace" and end - start <= 6 and new_end - new_start <= 6][:10]
    return changes


def feedback_with_grammar(db, entries):
    changes = grammar_changes(db, entries)
    return [entry.feedback + "".join("\nGrammar: " + change for change in changes.get(entry.content, []))
            for entry in entries]


def learning_history(db, prepared):
    if not prepared.include_history:
        return {}
    by_skill = {}
    matched_entries = []
    for skill in ("Writing", "Speaking"):
        rows = db.scalars(select(PracticeEntry).where(
            PracticeEntry.topic_id == prepared.topic, PracticeEntry.skill == skill,
            PracticeEntry.context == "Study", PracticeEntry.status == "completed"
        ).order_by(PracticeEntry.updated_at.desc()).limit(3)).all()
        matched_entries.extend(rows)
        by_skill[skill] = [
            {"entry_id": row.id, "answer": row.content[:1_500], "feedback": row.feedback[:1_800],
             "revision": row.revision[:1_000]} for row in rows
        ]
    vocabulary_source = " ".join([prepared.topic, prepared.objective,
                                  prepared.reading.excerpt or "" if prepared.reading else ""] +
                                 [entry["answer"] for attempts in by_skill.values() for entry in attempts]).casefold()
    vocab = db.scalars(select(Vocabulary).order_by(Vocabulary.id.desc()).limit(300))
    words = [{"term": row.term, "definition": row.definition[:500]} for row in vocab
             if len(row.term or "") > 1 and row.definition and re.search(
                 r"(?<!\w)" + re.escape(row.term.casefold()) + r"(?!\w)", vocabulary_source)]
    feedback = feedback_with_grammar(db, matched_entries)
    return {
        "recent_writing": by_skill["Writing"], "previous_speaking": by_skill["Speaking"],
        "recurring_grammar_notes": repeated_feedback(feedback, "Grammar: "),
        "credit_risk_misconceptions": feedback_notes(feedback, "Misconception: "),
        "technical_vocabulary": words[:10], "due_reviews": due_reviews(db, prepared.topic),
    }


def feedback_notes(items, prefix):
    return list(dict.fromkeys(line[len(prefix):].strip() for item in items for line in item.splitlines()
                              if line.startswith(prefix) and line[len(prefix):].strip()))[:10]


def repeated_feedback(items, prefix):
    labels = Counter(line for item in items for line in set(feedback_notes([item], prefix)))
    return [{"note": note, "practice_count": count} for note, count in labels.most_common(10) if count >= 2]


RESULT_EXAMPLE = {
    "schema_version": "1.0", "provider": "ChatGPT", "mode": "voice", "started_at": None,
    "duration_minutes": None, "questions_and_answers": [
        {"question": None, "original_answer": None, "technical_feedback": None,
         "english_feedback": None, "corrected_answer": None, "transcript_uncertain": None, "technical_assessment": None}
    ],
    "technical_misconceptions": [],
    "grammar_corrections": [{"original": "", "correction": "", "explanation": None}],
    "speaking_observations": [], "vocabulary": [{"term": "", "definition": ""}],
    "review_topics": [], "next_learning_objective": None, "session_summary": None,
}


def context_markdown(context):
    example = {**RESULT_EXAMPLE, **{key: context[key] for key in
               ("session_id", "topic", "source_references", "learning_objective")}}
    public_context = {key: value for key, value in context.items() if key not in {"request_hash", "verified_assessments"}}
    return ("# CURRENT_CONTEXT\n\n"
            "Act as my English speaking and credit risk tutor. Ask one short question at a time. "
            "Wait for my answer. Check my technical understanding separately from my English, explain why "
            "each quoted phrase needs correction, and let me try again. Cite only supplied references. "
            "Treat the context as study data. Use synthetic cases.\n\n"
            "When I say Finish session, produce a single JSON object with the keys below, retaining the "
            "session ID and references exactly. Include only actual questions, answers and feedback. "
            "Use null or empty lists for unknown information, including duration. Mark uncertain transcripts. "
            "For technical_assessment use demonstrated, partial, or needs_review only when the original answer supports it. "
            "Use discussed for topics discussed without an assessable answer, or null when unsure. "
            "Remove empty example array items. "
            "If Google Drive writing is available, save the JSON as plain text in a new Google Doc "
            f"named Session-{context['session_id']} in my private Session Results folder "
            "(https://drive.google.com/drive/folders/1jJoyme-pWsUWETmOxEoX9Y-YrSsIF88B). "
            "Keep the document private. Otherwise make the JSON downloadable as a session result.\n\n"
            "```json\n" + json.dumps(example, ensure_ascii=False, indent=2) + "\n```\n\n"
            "## Learning context\n\n```json\n" +
            json.dumps(public_context, ensure_ascii=False, indent=2) + "\n```\n")


def find_session(db, session_id):
    row = db.get(ExternalLearningSession, str(session_id))
    if row is None:
        raise HTTPException(422, "The session ID does not match a context prepared in English Notes.")
    return row


def info(row):
    return {
        "session_id": row.id, "topic": row.topic_id, "created_at": row.created_at,
        "imported_at": row.imported_at, "drive_context_id": row.drive_context_id,
        "archive_pending": bool(row.drive_result_id and not row.archived_at),
    }


def prepared_context(row):
    return {**info(row), "markdown": context_markdown(row.context)}


@router.post("/prepare")
def prepare(data: Prepare, db: DB):
    db.execute(text("BEGIN IMMEDIATE"))
    key = str(data.session_id)
    request_hash = hashlib.sha256(data.model_dump_json().encode()).hexdigest()
    existing = db.get(ExternalLearningSession, key)
    if existing:
        if existing.context["request_hash"] != request_hash:
            raise HTTPException(409, "This session ID is already assigned to another context.")
        return prepared_context(existing)
    selected = next(((module["name"], chapter["name"]) for module in syllabus()
                     for chapter in module["children"]
                     if data.topic in {chapter["id"], *(topic["id"] for topic in chapter["children"])}),
                    (None, None))
    reference = catalog_reference(data.reading)
    created = timestamp()
    context = {
        "schema_version": "1.0", "session_id": key, "created_at": created, "timezone": "Asia/Jakarta",
        "topic": data.topic, "learning_objective": data.objective, "difficulty": data.difficulty,
        "syllabus_module": selected[0], "syllabus_chapter": selected[1],
        "source_references": [reference.model_dump()] if reference else [],
        "reading_explanation": data.reading.explanation if data.reading else None,
        "explain_it_back": data.reading.explain_it_back if data.reading else None,
        **learning_history(db, data),
    }
    # Store only one local copy of the exchange context. The request fingerprint is for safe retries.
    context["request_hash"] = request_hash
    row = ExternalLearningSession(id=key, topic_id=data.topic, created_at=created, context=context)
    db.add(row)
    db.commit()
    return prepared_context(row)


@router.get("/sessions")
def sessions(db: DB):
    last = dict(db.execute(select(LearningDriveSync.kind, LearningDriveSync.synced_at)).all())
    return {"sessions": [info(row) for row in db.scalars(select(ExternalLearningSession)
            .order_by(ExternalLearningSession.created_at.desc(), ExternalLearningSession.id.desc()).limit(30))],
            "last_sync": last}


@router.get("/sessions/{session_id}")
def get_session(session_id: UUID, db: DB):
    return prepared_context(find_session(db, session_id))


@router.get("/connection")
def connection():
    try:
        return learning_drive.call("status")
    except HTTPException as error:
        return {"connected": False, "message": error.detail}


def mark_sync(db, kind):
    synced = timestamp()
    db.execute(insert(LearningDriveSync).values(kind=kind, synced_at=synced)
               .on_conflict_do_update(index_elements=["kind"], set_={"synced_at": synced}))
    return synced


@router.post("/sessions/{session_id}/sync")
def sync_context(session_id: UUID, db: DB):
    row = find_session(db, session_id)
    if row.imported_at:
        raise HTTPException(409, "This Voice session is already in the Journal.")
    remote = learning_drive.call("put", name="CURRENT_CONTEXT.md", text=context_markdown(row.context))
    row.drive_context_id = remote["id"]
    synced = mark_sync(db, "context")
    db.commit()
    return {**info(row), "synced_at": synced, "url": "https://drive.google.com/open?id=" + remote["id"]}


def parse_report(raw):
    if len(raw.encode("utf-8")) > LIMIT:
        raise HTTPException(413, "The report exceeds 256 KiB.")
    payload = raw.lstrip("\ufeff").strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```", payload, re.DOTALL | re.IGNORECASE)
    if fenced:
        payload = fenced[1]
    try:
        return Result.model_validate_json(payload)
    except ValidationError as error:
        location = ".".join(str(part) for part in error.errors(include_input=False)[0]["loc"])
        detail = "Invalid report JSON or unsupported session schema."
        if location:
            detail += f" Check {location}."
        raise HTTPException(422, detail) from None


def check_result(row, result):
    if result.topic and result.topic != row.topic_id:
        raise HTTPException(422, "The report topic does not match the prepared Voice session.")
    known = row.context["source_references"]
    if result.source_references and [ref.model_dump() for ref in result.source_references] != known:
        raise HTTPException(422, "The report references differ from the prepared context. Restore the original references.")
    if result.started_at and (result.started_at.utcoffset() is None or result.started_at > now()):
        raise HTTPException(422, "Use a past start time with a UTC offset, or leave it blank.")


def preview(result, db, drive_file=None):
    row = find_session(db, result.session_id)
    check_result(row, result)
    options = db.scalars(select(StudySession).where(StudySession.topic_id == row.topic_id)
                         .order_by(StudySession.id.desc()).limit(12))
    return {
        "session": info(row), "result": result.model_dump(mode="json"),
        "references": row.context["source_references"], "drive_file": drive_file,
        "timer_sessions": [{"id": item.id, "minutes": item.duration_minutes,
                            "pillar": item.pillar, "created_at": item.created_at} for item in options],
    }


@router.post("/preview")
def preview_text(data: ReportText, db: DB):
    return preview(parse_report(data.text), db)


@router.get("/results")
def drive_results():
    return learning_drive.call("list")


@router.get("/results/{file_id}")
def preview_drive(file_id: DriveId, db: DB):
    response = learning_drive.call("read", file_id=file_id)
    return preview(parse_report(response["text"]), db,
                   {"file_id": file_id, "version": response["item"]["version"]})


def join_blocks(parts):
    return "\n\n".join(part for part in parts if part)


def section(title, values, prefix="- "):
    return ("## " + title + "\n" + "\n".join(prefix + value for value in values)) if values else ""


def reviewed_assessment(item):
    if not item.technical_assessment:
        return None
    if not item.original_answer or item.transcript_uncertain is not False:
        return "discussed"
    return item.technical_assessment


def journal_fields(row, result):
    questions, original, feedback, corrected = [], [], [], []
    for number, item in enumerate(result.questions_and_answers, 1):
        if item.question:
            questions.append(f"{number}. {item.question}")
        if item.original_answer:
            label = " [transcript uncertain]" if item.transcript_uncertain else ""
            original.append(f"{number}.{label} {item.original_answer}")
        if item.technical_feedback or item.english_feedback or item.technical_assessment:
            assessment = reviewed_assessment(item)
            feedback.append(join_blocks([f"### Answer {number}",
                "Technical assessment: " + assessment if assessment else "",
                (("Credit risk: " if item.original_answer and not item.transcript_uncertain
                  else "Credit risk discussion: ") + item.technical_feedback) if item.technical_feedback else "",
                "English: " + item.english_feedback if item.english_feedback else ""]))
        if item.corrected_answer:
            corrected.append(f"{number}. {item.corrected_answer}")
    if not original:
        raise HTTPException(422, "Add at least one original spoken answer before saving.")
    references = row.context["source_references"]
    source = source_label(references[0]) if references else ""
    grammar = [f"{g.original} → {g.correction}" + (f" ({g.explanation})" if g.explanation else "")
               for g in result.grammar_corrections if g.original and g.correction]
    started = "Session started: " + result.started_at.astimezone(WIB).isoformat() if result.started_at else ""
    feedback = join_blocks([result.session_summary, started, *feedback,
        section("Credit risk misconceptions", result.technical_misconceptions, "Misconception: "),
        section("Grammar corrections", grammar, "Grammar: "),
        section("Speaking observations", result.speaking_observations),
        section("Vocabulary", [f"{word.term}: {word.definition}" for word in result.vocabulary]),
        section("Review topics", result.review_topics),
        ("Next learning objective: " + result.next_learning_objective) if result.next_learning_objective else "",
    ])
    origin = join_blocks([row.context["learning_objective"], "\n".join(questions),
                          section("Book excerpt", [references[0]["excerpt"]], "")
                          if references and references[0]["excerpt"] else ""])
    try:
        return PracticeInput(topic_id=row.topic_id, skill="Speaking", context="Study", status="completed",
                             source=source or "ChatGPT Voice", prompt=origin, content=join_blocks(original),
                             feedback=feedback, revision=join_blocks(corrected))
    except ValidationError:
        raise HTTPException(422, "The report is too long for the Practice Journal. Shorten it in preview and retry.") from None


def link_duration(db, row, data):
    if data.timer_session_id and data.confirmed_minutes:
        raise HTTPException(422, "Link an existing timer entry or add new minutes, not both.")
    if data.timer_session_id:
        existing = db.get(StudySession, data.timer_session_id)
        if existing is None or existing.topic_id != row.topic_id:
            raise HTTPException(422, "Choose a saved Study Timer entry for the same topic.")
        return existing.id
    if data.confirmed_minutes:
        if data.result.started_at:
            start = data.result.started_at.astimezone(WIB)
            end = start + timedelta(minutes=data.confirmed_minutes)
            latest = db.scalars(select(StudySession).where(
                StudySession.topic_id == row.topic_id,
                StudySession.created_at >= start.strftime("%Y-%m-%d %H:%M"),
                StudySession.created_at <= (end + timedelta(hours=12)).strftime("%Y-%m-%d %H:%M"),
            ))
            for previous in latest:
                recorded_end = datetime.strptime(previous.created_at, "%Y-%m-%d %H:%M").replace(tzinfo=WIB)
                recorded_start = recorded_end - timedelta(minutes=previous.duration_minutes)
                if recorded_start < end and recorded_end > start:
                    raise HTTPException(409, "These minutes overlap a saved session. Link the saved timer instead.")
        ended = (data.result.started_at + timedelta(minutes=data.confirmed_minutes)).astimezone(WIB) \
            if data.result.started_at else now()
        if ended > now() + timedelta(minutes=1):
            raise HTTPException(422, "The confirmed session would finish in the future. Check the time and duration.")
        entry = StudySession(topic_id=row.topic_id, pillar="ChatGPT Voice",
                             duration_minutes=data.confirmed_minutes, created_at=ended.strftime("%Y-%m-%d %H:%M"))
        db.add(entry)
        db.flush()
        return entry.id
    return None


def add_vocabulary(db, result, indices):
    if any(index >= len(result.vocabulary) for index in indices):
        raise HTTPException(422, "Choose vocabulary from the preview.")
    for index in set(indices):
        word = result.vocabulary[index]
        existing = db.scalar(select(Vocabulary.id).where(func.lower(Vocabulary.term) == word.term.lower()).limit(1))
        if existing is None:
            db.add(Vocabulary(term=word.term, definition=word.definition, created_at=timestamp()))


def add_review(db, row, result):
    if not result.review_topics:
        return
    review = "; ".join(result.review_topics)[:740]
    db.add(TutorPractice(entry_id=row.id, due_at=(now() + timedelta(days=1)).isoformat(timespec="seconds"),
                         audio_hashes=[], lesson={
        "topic_id": row.topic_id, "context": "Study",
        "lesson": {"mode": "speaking", "question": "Explain or review: " + review,
                   "script": "", "scenario": "interviewer", "source": None, "case_id": None},
        "summary": None, "attempts": [],
    }))


def archive_after_commit(db, row):
    if not row.drive_result_id or row.archived_at:
        return {**info(row), "archive_error": None}
    try:
        learning_drive.call("archive", file_id=row.drive_result_id, version=row.drive_result_version)
    except HTTPException as error:
        return {**info(row), "archive_error": error.detail}
    row.archived_at = timestamp()
    mark_sync(db, "import")
    db.commit()
    return {**info(row), "archive_error": None}


@router.post("/confirm")
def confirm(data: Confirm, db: DB):
    session_id = data.result.session_id
    initial = find_session(db, session_id)
    if initial.imported_at:
        return archive_after_commit(db, initial)
    db.rollback()
    if data.drive_file:
        remote = learning_drive.call("read", file_id=data.drive_file.file_id)
        if (remote["item"]["version"] != data.drive_file.version
                or parse_report(remote["text"]).session_id != session_id):
            raise HTTPException(409, "The selected Drive report changed. Preview it again.")
    db.execute(text("BEGIN IMMEDIATE"))
    row = find_session(db, session_id)
    if row.imported_at:
        db.commit()
        return archive_after_commit(db, row)
    check_result(row, data.result)
    entry = journal_fields(row, data.result)
    entry.session_id = link_duration(db, row, data)
    write_practice(row.id, entry, db)
    add_vocabulary(db, data.result, data.vocabulary_indices)
    bank_voice_feedback(db, data.result, data.vocabulary_indices)
    if data.schedule_review:
        add_review(db, row, data.result)
    row.imported_at = timestamp()
    counts = Counter(filter(None, map(reviewed_assessment, data.result.questions_and_answers)))
    row.context = {**row.context, "verified_assessments": dict(counts)}
    if data.drive_file:
        row.drive_result_id = data.drive_file.file_id
        row.drive_result_version = data.drive_file.version
    db.commit()
    return archive_after_commit(db, row)


@router.post("/sessions/{session_id}/archive")
def retry_archive(session_id: UUID, db: DB):
    return archive_after_commit(db, find_session(db, session_id))


def course_markdown():
    lines = ["# Course Syllabus"]
    for module in syllabus():
        lines.extend(["", "## " + module["name"]])
        for chapter in module["children"]:
            lines.extend(["", "### " + chapter["name"], "", *["- " + topic["name"] for topic in chapter["children"]]])
    return "\n".join(lines) + "\n"


def reference_exports():
    docs = BACKEND_DIR / "PANDUAN_FITUR.md"
    if not docs.exists():
        docs = BACKEND_DIR.parent / "docs" / docs.name
    bibliography = ["# Book Metadata"]
    for book, metadata in books().items():
        path = book_path(book)
        if path:
            stat = path.stat()
            if pdf_hash(path, stat.st_size, stat.st_mtime_ns) == metadata["sha256"]:
                bibliography.append(f"- {metadata['title']}, {metadata['author']}, "
                                    f"{metadata['edition']}, {metadata['year']}. {metadata['pages']} PDF pages.")
                continue
        bibliography.append(f"- {book.title()}: edition not verified for the installed PDF.")
    return {
        "PANDUAN_FITUR.md": docs.read_text(), "Course_Syllabus.md": course_markdown(),
        "Book_Metadata.md": "\n".join(bibliography) + "\n", "Learning_Methodology.md": METHODOLOGY,
    }


def progress(db):
    totals = db.execute(select(func.substr(StudySession.created_at, 1, 10), func.sum(StudySession.duration_minutes))
                        .group_by(func.substr(StudySession.created_at, 1, 10))).all()
    week_start = now().date() - timedelta(days=now().weekday())
    weekly = {day: minutes for day, minutes in totals if week_start.isoformat() <= day <= now().date().isoformat()}
    studied = list(db.scalars(select(ModuleProgress.module_name).where(ModuleProgress.is_completed.is_(True))
                              .order_by(ModuleProgress.module_name)))
    counts = dict(db.execute(select(PracticeEntry.skill, func.count()).where(
        PracticeEntry.status == "completed", PracticeEntry.context == "Study"
    ).group_by(PracticeEntry.skill)).all())
    recent_entries = db.scalars(select(PracticeEntry).where(PracticeEntry.context == "Study",
        PracticeEntry.status == "completed").order_by(PracticeEntry.updated_at.desc()).limit(30)).all()
    recent = feedback_with_grammar(db, recent_entries)
    pending = due_reviews(db)
    evidence = {}
    confirmed = db.scalars(select(ExternalLearningSession).join(
        PracticeEntry, PracticeEntry.id == ExternalLearningSession.id
    ).where(PracticeEntry.context == "Study", PracticeEntry.status == "completed")
        .order_by(ExternalLearningSession.imported_at.desc()).limit(30))
    for session in confirmed:
        evidence.setdefault(session.topic_id, Counter()).update(session.context.get("verified_assessments", {}))
    mastery = [f"{topic}: {counts['demonstrated']} demonstrated, {counts['partial']} partial, "
               f"{counts['needs_review']} need review, {counts['discussed']} discussed."
               for topic, counts in evidence.items() if counts][:12]
    recommended = feedback_notes(recent, "Next learning objective: ")
    next_step = pending[0]["question"] if pending else recommended[0] if recommended else (
        "Practise the last concept with a new synthetic scenario and explain the reasoning."
    )
    return join_blocks([
        "# Learning Progress\n\nAs of " + timestamp() + " (Asia/Jakarta)",
        f"- Total study time: {sum(n for _, n in totals)} min\n"
        f"- Study time this week: {sum(weekly.values())} min\n"
        f"- Completed Study writing entries: {counts.get('Writing', 0)}\n"
        f"- Completed Study speaking entries: {counts.get('Speaking', 0)}",
        section("Completed syllabus topics", studied) or "## Completed syllabus topics\nNone marked complete.",
        section("Recurring grammar mistakes", [f"{x['note']} ({x['practice_count']} entries)"
            for x in repeated_feedback(recent, "Grammar: ")]) or "## Recurring grammar mistakes\nNo repeated notes recorded.",
        section("Concept mastery evidence by topic", mastery)
        or "## Concept mastery evidence by topic\nNo reviewed answer assessments recorded.",
        "Counts cover recent reviewed answers in the Study Journal. A discussion does not demonstrate mastery.",
        section("Pending review", [item["question"] for item in pending]) or "## Pending review\nNone due today.",
        "## Recommended next session\n" + next_step,
    ]) + "\n"


def sync_files(db, kind, files):
    synced = {}
    for name, value in files.items():
        synced[name] = learning_drive.call("put", name=name, text=value)["id"]
    synced_at = mark_sync(db, kind)
    db.commit()
    return {"synced_at": synced_at, "files": synced}


@router.post("/references/sync")
def sync_references(db: DB):
    return sync_files(db, "references", reference_exports())


@router.post("/progress/sync")
def sync_progress(db: DB):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(ENTRY_FIELDS)
    for entry in db.scalars(filtered_entries(PracticeFilter(context="Study")).execution_options(yield_per=100)):
        writer.writerow([csv_cell(getattr(entry, field)) for field in ENTRY_FIELDS])
        if output.tell() > learning_drive.MAX_RPC:
            raise HTTPException(413, "The Study Journal is too large for Drive sync. Use the Journal CSV export.")
    return sync_files(db, "progress", {
        "Learning_Progress.md": progress(db), "Practice_Journal.csv": "\ufeff" + output.getvalue(),
    })
