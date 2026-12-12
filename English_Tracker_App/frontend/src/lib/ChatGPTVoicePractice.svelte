<script>
  import { requestJson } from '../practice.js';
  import { copyText } from './clipboard.js';

  export let afterSave = () => {};
  export let timerRunning = false;

  const inbox = 'https://drive.google.com/drive/folders/1jJoyme-pWsUWETmOxEoX9Y-YrSsIF88B';
  const contextFolder = 'https://drive.google.com/drive/folders/1uzv_ZZA-jAdVnDYzhozrd1Rm8C88EPQc';
  const button = 'ui-button';
  const primary = 'ui-button ui-primary';
  const input = 'ui-input';
  let dialog;
  let step = 'prepare';
  let connection = null;
  let syncTimes = {};
  let sessions = [];
  let reports = [];
  let current = null;
  let reportText = '';
  let preview = null;
  let result = null;
  let timerMode = 'none';
  let timerId = '';
  let minutes = '';
  let vocabulary = [];
  let scheduleReview = true;
  let topic = '';
  let objective = '';
  let difficulty = 'intermediate';
  let reading = null;
  let includeHistory = true;
  let syncOnPrepare = true;
  let pendingPrepare;
  let busy = '';
  let error = '';
  let notice = '';
  let editJson = false;
  let correctedJson = '';
  let copied = false;

  function api(path, payload) {
    return requestJson('/external-learning' + path, payload === undefined ? undefined : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    });
  }

  async function run(label, work) {
    if (busy) return;
    busy = label;
    error = '';
    notice = '';
    try {
      await work();
    } catch (problem) {
      error = problem.message;
    } finally {
      busy = '';
    }
  }

  async function refreshSessions() {
    const state = await api('/sessions');
    sessions = state.sessions;
    syncTimes = state.last_sync;
  }

  async function checkDrive() {
    connection = await api('/connection');
    if (connection.connected && step === 'import') await refreshReports();
  }

  async function refreshReports() {
    reports = await api('/results');
    if (preview || reportText.trim() || !current || current.imported_at) return;
    const matches = reports.filter(file => file.name.includes(current.session_id));
    const file = matches.length === 1 ? matches[0] : reports.length === 1 ? reports[0] : null;
    if (file) {
      const candidate = await api('/results/' + file.id);
      if (candidate.session.session_id === current.session_id && !preview && !reportText.trim()) {
        usePreview(candidate);
      }
    }
  }

  export function open(topicId, source = null) {
    if (dialog.open) return;
    if (!current || topic !== topicId) {
      topic = topicId;
      reading = source ? { ...source } : null;
      objective = '';
    } else if (source?.excerpt) {
      reading = { ...source };
    }
    dialog.showModal();
    run('Loading sessions…', async () => {
      await refreshSessions();
      const pending = sessions.find(session => !session.imported_at);
      if (!current && pending) current = await api('/sessions/' + pending.session_id);
      await checkDrive();
    });
  }

  function resume(id) {
    if (!id) return;
    run('Opening saved learning context…', async () => {
      current = await api('/sessions/' + id);
      notice = 'Prepared context reopened.';
    });
  }

  function switchStep(next) {
    step = next;
    if (step === 'import' && connection?.connected) run('Checking Drive for session results…', refreshReports);
  }

  async function writeContext() {
    const synced = await api('/sessions/' + current.session_id + '/sync', {});
    current = { ...current, ...synced };
    syncTimes = { ...syncTimes, context: synced.synced_at };
    notice = 'CURRENT_CONTEXT.md synced to Google Drive.';
  }

  async function prepare(event) {
    event.preventDefault();
    await run('Preparing your learning context…', async () => {
      const values = {
        topic, objective: objective.trim(), difficulty, include_history: includeHistory,
        reading: reading ? { ...reading, pdf_page: Number(reading.pdf_page) || null } : null,
      };
      const signature = JSON.stringify(values);
      if (!pendingPrepare || pendingPrepare.signature !== signature) {
        pendingPrepare = { signature, id: crypto.randomUUID() };
      }
      current = await api('/prepare', { ...values, session_id: pendingPrepare.id });
      pendingPrepare = null;
      notice = 'Context prepared. Waiting for a session result.';
      if (connection?.connected && syncOnPrepare) {
        try {
          await writeContext();
        } catch (problem) {
          error = 'Context saved in English Notes. Drive sync failed: ' + problem.message;
        }
      }
      await refreshSessions();
    });
  }

  async function copyContext() {
    copied = await copyText(current.markdown);
    notice = copied ? 'Copied. Paste this into the ChatGPT Project, then start Voice.' :
      'Copy the context from the text box below.';
  }

  function usePreview(value) {
    preview = value;
    result = value.result;
    timerMode = 'none';
    timerId = '';
    minutes = result.duration_minutes ?? '';
    vocabulary = [];
    scheduleReview = true;
    editJson = false;
    notice = preview.session.imported_at ? 'This session is already in the Journal.' : 'Result ready for review.';
  }

  function loadReport(fileId) {
    run('Validating the session report…', async () => {
      preview = null;
      usePreview(fileId ? await api('/results/' + fileId) : await api('/preview', { text: reportText }));
    });
  }

  async function selectFile(event) {
    const file = event.currentTarget.files[0];
    if (!file) return;
    error = '';
    if (file.size > 262144) {
      error = 'The report exceeds 256 KiB.';
      return;
    }
    try {
      reportText = await file.text();
      preview = null;
    } catch {
      error = 'Could not read this file.';
    }
  }

  function openJson() {
    correctedJson = JSON.stringify(result, null, 2);
    editJson = true;
  }

  function applyJson() {
    run('Validating preview edits…', async () => {
      const value = await api('/preview', { text: correctedJson });
      if (value.session.session_id !== preview.session.session_id) {
        throw new Error('Keep the original session ID. Import a different report separately.');
      }
      result = value.result;
      vocabulary = [];
      editJson = false;
      notice = 'Preview edits applied.';
    });
  }

  function save(event) {
    event.preventDefault();
    run('Saving the session to Practice Journal…', async () => {
      if (timerMode === 'new' && timerRunning) throw new Error('Pause and save the Study Timer before adding Voice minutes.');
      const response = await api('/confirm', {
        result,
        drive_file: preview.drive_file,
        confirmed_minutes: timerMode === 'new' ? Number(minutes) : null,
        timer_session_id: timerMode === 'link' ? Number(timerId) : null,
        vocabulary_indices: vocabulary,
        schedule_review: scheduleReview,
      });
      preview = { ...preview, session: response };
      if (current?.session_id === response.session_id) current = { ...current, ...response };
      notice = 'Imported successfully to Practice Journal.';
      if (response.archive_error) error = 'Journal saved. Drive archive pending: ' + response.archive_error;
      afterSave();
      await refreshSessions();
      if (connection?.connected && !response.archive_pending) await refreshReports();
    });
  }

  function retryArchive(id) {
    run('Archiving the saved report…', async () => {
      const response = await api('/sessions/' + id + '/archive', {});
      if (response.archive_error) throw new Error(response.archive_error);
      if (preview?.session.session_id === id) preview = { ...preview, session: response };
      if (current?.session_id === id) current = { ...current, ...response };
      notice = 'Drive report archived. The Journal and study time were kept as saved.';
      await refreshSessions();
      if (connection?.connected) await refreshReports();
    });
  }

  function syncExports(kind) {
    run('Syncing ' + kind + ' to Google Drive…', async () => {
      const response = await api('/' + kind + '/sync', {});
      syncTimes = { ...syncTimes, [kind]: response.synced_at };
      notice = kind === 'progress' ? 'Learning progress and Study Journal CSV synced.' :
        'Syllabus, guide, methodology, and book metadata synced.';
    });
  }

  const showTime = time => time ? new Date(time).toLocaleString('id-ID', { timeZone: 'Asia/Jakarta' }) + ' WIB' : '';
</script>

<dialog class="ui-dialog max-w-3xl" bind:this={dialog} aria-labelledby="external-voice-title">
  <div class="flex items-start justify-between gap-3">
    <div>
      <h2 class="ui-dialog-title" id="external-voice-title">ChatGPT Voice Practice</h2>
      <p class="mt-1 text-sm text-slate-300">{connection === null ? 'Checking Google Drive…' :
        connection.connected ? 'Google Drive connected' : 'Google Drive disconnected'}</p>
      {#if connection?.message}<p class="mt-1 text-xs text-slate-300">{connection.message}</p>{/if}
    </div>
    <button type="button" class="ui-button ui-quiet" on:click={() => dialog.close()}>Close</button>
  </div>
  <div class="ui-actions my-4" role="group" aria-label="Voice practice views">
    <button type="button" class={button} aria-pressed={step === 'prepare'} disabled={!!busy} on:click={() => switchStep('prepare')}>Prepare context</button>
    <button type="button" class={button} aria-pressed={step === 'import'} disabled={!!busy} on:click={() => switchStep('import')}>Import result</button>
    <button type="button" class={button} aria-pressed={step === 'progress'} disabled={!!busy} on:click={() => switchStep('progress')}>Progress & references</button>
  </div>
  {#if busy || notice}<p role="status" class="my-3 text-sm text-teal-200">{busy || notice}</p>{/if}
  {#if error}<p role="alert" class="my-3 text-sm text-rose-200">{error}</p>{/if}
  {#if step === 'prepare'}
    <form class="grid gap-3" on:submit={prepare}>
      <label class="ui-label">Learning topic
        <input class={input} bind:value={topic} maxlength="240" required />
      </label>
      <label class="ui-label">Speaking objective
        <input class={input} bind:value={objective} maxlength="500" placeholder="Explain a concept or rehearse an interview answer" required />
      </label>
      <label class="ui-label">Difficulty
        <select class={input} bind:value={difficulty}>
          <option value="beginner">Beginner</option><option value="intermediate">Intermediate</option><option value="advanced">Advanced</option>
        </select>
      </label>
      <details class="ui-details px-3" open={!!reading?.excerpt}>
        <summary>Book and excerpt</summary>
        {#if reading}
          <div class="grid gap-3 pb-3">
            <div class="grid grid-cols-2 gap-3">
              <label class="ui-label">Book<select class={input} bind:value={reading.book}><option value="anderson">Anderson</option><option value="siddiqi">Siddiqi</option></select></label>
              <label class="ui-label">PDF page<input class={input} type="number" min="1" max="10000" bind:value={reading.pdf_page} /></label>
            </div>
            <div class="grid grid-cols-2 gap-3">
              <label class="ui-label">Chapter, if known<input class={input} maxlength="500" bind:value={reading.chapter} /></label>
              <label class="ui-label">Printed page, if known<input class={input} maxlength="40" bind:value={reading.printed_page} /></label>
            </div>
            <label class="ui-label">Book excerpt<textarea class={input} maxlength="4000" rows="3" bind:value={reading.excerpt}></textarea></label>
            <label class="ui-label">Reading Companion explanation<textarea class={input} maxlength="4000" rows="2" bind:value={reading.explanation}></textarea></label>
            <label class="ui-label">Explain it back response<textarea class={input} maxlength="4000" rows="2" bind:value={reading.explain_it_back}></textarea></label>
            <button type="button" class={button} on:click={() => reading = null}>Remove book reference</button>
          </div>
        {:else}
          <button type="button" class={button} on:click={() => reading = { book: 'anderson' }}>Add book reference</button>
        {/if}
      </details>
      <label class="flex items-center gap-2 text-sm"><input type="checkbox" bind:checked={includeHistory} /> Include matching Study journal history, vocabulary, and due reviews</label>
      {#if connection?.connected}
        <label class="flex items-center gap-2 text-sm"><input type="checkbox" bind:checked={syncOnPrepare} /> Sync prepared context to Google Drive</label>
      {/if}
      <p class="text-xs text-slate-300">Use personal study material and synthetic cases. Keep workplace and customer data out of the export.</p>
      <button type="submit" class={primary} disabled={!!busy || !objective.trim()}>Prepare ChatGPT Voice Session</button>
    </form>
    {#if sessions.some(session => !session.imported_at && session.session_id !== current?.session_id)}
      <label class="ui-label mt-4">Open another prepared context
        <select class={input} disabled={!!busy} on:change={event => resume(event.currentTarget.value)}>
          <option value="">Choose a Voice session</option>
          {#each sessions.filter(session => !session.imported_at) as session (session.session_id)}
            <option value={session.session_id} selected={session.session_id === current?.session_id}>
              {session.topic} · {showTime(session.created_at)}
            </option>
          {/each}
        </select>
      </label>
    {/if}
    {#if current}
      <section class="mt-4 grid gap-3 rounded-xl border border-slate-700 p-3" aria-label="Current Voice session">
        <p class="text-sm">{current.topic} · {current.imported_at ? 'Imported' : 'Waiting for result'}</p>
        <p class="break-all text-xs text-slate-300">Session ID {current.session_id}</p>
        {#if syncTimes.context}<p class="text-xs text-slate-300">Last context sync · {showTime(syncTimes.context)}</p>{/if}
        <div class="ui-actions">
          <button type="button" class={button} disabled={!!busy} on:click={copyContext}>Copy Context for ChatGPT</button>
          <button type="button" class={button} disabled={!!busy || !connection?.connected || !!current.imported_at} on:click={() => run('Syncing context to Google Drive…', writeContext)}>Sync Context to Google Drive</button>
          <a class={button} href={current.drive_context_id ? 'https://drive.google.com/open?id=' + current.drive_context_id : contextFolder} target="_blank" rel="noopener">Open Google Drive Context</a>
        </div>
        <details class="ui-details px-3" open={!copied}>
          <summary>Learning context</summary>
          <label class="ui-label">Context to paste into ChatGPT<textarea class={input} rows="7" readonly value={current.markdown}></textarea></label>
        </details>
      </section>
    {/if}
  {:else if step === 'import'}
    <div class="grid gap-3">
      <div class="ui-actions">
        <a class={button} href={inbox} target="_blank" rel="noopener">Open Session Results in Drive</a>
        <button type="button" class={button} disabled={!!busy || !connection?.connected} on:click={() => run('Checking Drive for session results…', refreshReports)}>Check for results</button>
      </div>
      {#if reports.length}
        <ul class="grid gap-2">
          {#each reports as report (report.id)}
            <li><button type="button" class={button} disabled={!!busy} on:click={() => loadReport(report.id)}>Preview {report.name}</button></li>
          {/each}
        </ul>
      {:else if connection?.connected}<p class="text-sm text-slate-300">Waiting for result in Google Drive.</p>{/if}
      <label class="ui-label">Upload JSON from ChatGPT<input type="file" accept=".json,application/json" on:change={selectFile} /></label>
      <label class="ui-label">Or paste the JSON session report
        <textarea class={input} rows="5" maxlength="262144" bind:value={reportText}></textarea>
      </label>
      <button type="button" class={primary} disabled={!!busy || !reportText.trim()} on:click={() => loadReport()}>Import ChatGPT Learning Result</button>
    </div>
    {#if preview}
      <section class="mt-5 border-t border-slate-700 pt-4" aria-label="Session report preview">
        <h3 class="ui-title">Session report preview</h3>
        <p class="break-all text-sm">{preview.session.topic} · {preview.session.session_id}</p>
        {#each preview.references as reference}
          <p class="mt-2 text-sm text-slate-300">
            {reference.title || reference.book} {reference.edition || ''} {reference.chapter || ''}
            {reference.pdf_page ? ' · PDF page ' + reference.pdf_page : ''}
            {reference.printed_page ? ' · Printed page ' + reference.printed_page : ''}
          </p>
          {#if reference.excerpt}<blockquote class="mt-2 border-l border-slate-600 pl-2 text-sm text-slate-300">{reference.excerpt}</blockquote>{/if}
        {/each}
        {#if preview.session.imported_at}
          <p class="mt-3 text-sm text-teal-200">Already saved to Practice Journal.</p>
          {#if preview.session.archive_pending}
            <button type="button" class={button} disabled={!!busy} on:click={() => retryArchive(preview.session.session_id)}>Retry Drive archive</button>
          {/if}
        {:else}
          <form class="mt-3 grid gap-3" on:submit={save}>
            {#each result.questions_and_answers as answer, index}
              <fieldset class="grid gap-2 rounded-xl border border-slate-700 p-3">
                <legend class="px-2 font-medium">Question {index + 1}</legend>
                <label class="ui-label">Question<textarea class={input} rows="2" bind:value={answer.question}></textarea></label>
                <label class="ui-label">Original spoken answer<textarea class={input} rows="3" bind:value={answer.original_answer}></textarea></label>
                <label class="flex items-center gap-2 text-sm"><input type="checkbox" bind:checked={answer.transcript_uncertain} /> Transcript uncertain</label>
                <label class="ui-label">Credit risk feedback<textarea class={input} rows="2" bind:value={answer.technical_feedback}></textarea></label>
                <label class="ui-label">Technical assessment
                  <select class={input} bind:value={answer.technical_assessment}>
                    <option value={null}>Unassessed</option>
                    <option value="discussed">Discussed</option>
                    <option value="demonstrated" disabled={answer.transcript_uncertain || !answer.original_answer}>Demonstrated in this answer</option>
                    <option value="partial" disabled={answer.transcript_uncertain || !answer.original_answer}>Partially demonstrated</option>
                    <option value="needs_review" disabled={answer.transcript_uncertain || !answer.original_answer}>Needs review</option>
                  </select>
                </label>
                <label class="ui-label">English feedback<textarea class={input} rows="2" bind:value={answer.english_feedback}></textarea></label>
                <label class="ui-label">Corrected answer<textarea class={input} rows="2" bind:value={answer.corrected_answer}></textarea></label>
              </fieldset>
            {/each}
            <label class="ui-label">Session summary<textarea class={input} rows="2" bind:value={result.session_summary}></textarea></label>
            {#if result.technical_misconceptions.length}
              <ul class="list-disc pl-5 text-sm">
                {#each result.technical_misconceptions as misconception}<li>Misconception: {misconception}</li>{/each}
              </ul>
            {/if}
            {#if result.grammar_corrections.length}
              <div class="grid gap-2 text-sm">
                <h4 class="font-medium">Grammar corrections</h4>
                {#each result.grammar_corrections as correction}
                  <p>{correction.original} → {correction.correction}{correction.explanation ? ' · ' + correction.explanation : ''}</p>
                {/each}
              </div>
            {/if}
            {#if result.vocabulary.length}
              <fieldset class="grid gap-2">
                <legend class="font-medium">Add selected terms to Technical Lexicon</legend>
                {#each result.vocabulary as word, index}
                  <label class="flex items-start gap-2 text-sm"><input type="checkbox" value={index} bind:group={vocabulary} /> {word.term} — {word.definition}</label>
                {/each}
              </fieldset>
            {/if}
            {#if result.review_topics.length}
              <label class="flex items-start gap-2 text-sm"><input type="checkbox" bind:checked={scheduleReview} /> Add to Review Practice: {result.review_topics.join(', ')}</label>
            {/if}
            {#if result.speaking_observations.length}<p class="text-sm">Speaking observations: {result.speaking_observations.join('; ')}</p>{/if}
            {#if result.next_learning_objective}<p class="text-sm">Next objective: {result.next_learning_objective}</p>{/if}
            {#if result.started_at}<p class="text-sm">Reported start: {showTime(result.started_at)}</p>{/if}
            <button type="button" class={button} disabled={!!busy || editJson} on:click={openJson}>Edit full report</button>
            {#if editJson}
              <label class="ui-label">Full report JSON<textarea class={input} rows="10" maxlength="262144" bind:value={correctedJson}></textarea></label>
              <div class="ui-actions">
                <button type="button" class={button} disabled={!!busy} on:click={applyJson}>Validate and apply edits</button>
                <button type="button" class={button} on:click={() => editJson = false}>Cancel edit</button>
              </div>
            {/if}
            <label class="ui-label">Actual study duration
              <select class={input} bind:value={timerMode}>
                <option value="none">Save result without adding minutes</option>
                <option value="link">Link time already recorded by Study Timer</option>
                <option value="new" disabled={timerRunning}>Add actual minutes that have not been recorded</option>
              </select>
            </label>
            {#if timerMode === 'link'}
              <label class="ui-label">Study Timer entry<select class={input} bind:value={timerId} required>
                <option value="">Choose a saved entry</option>
                {#each preview.timer_sessions as entry}
                  <option value={entry.id}>{entry.created_at} · {entry.pillar} · {entry.minutes} min</option>
                {/each}
              </select></label>
            {:else if timerMode === 'new'}
              <label class="ui-label">Confirm actual unrecorded minutes<input class={input} type="number" min="1" max="720" bind:value={minutes} required /></label>
            {/if}
            <button type="submit" class={primary} disabled={!!busy || editJson}>Confirm &amp; Save to Practice Journal</button>
          </form>
        {/if}
      </section>
    {/if}
    {#if sessions.some(session => session.archive_pending)}
      <section class="mt-4 grid gap-2" aria-label="Reports waiting to be archived">
        <h3 class="ui-title">Drive archive pending</h3>
        {#each sessions.filter(session => session.archive_pending) as session}
          <button type="button" class={button} disabled={!!busy} on:click={() => retryArchive(session.session_id)}>Retry archive · {session.topic}</button>
        {/each}
      </section>
    {/if}
  {:else}
    <section class="grid gap-3">
      <button type="button" class={button} disabled={!!busy} on:click={() => run('Checking the Google Drive connection…', checkDrive)}>Check Google Drive connection</button>
      <button type="button" class={primary} disabled={!!busy || !connection?.connected} on:click={() => syncExports('progress')}>Sync Learning Progress</button>
      <button type="button" class={button} disabled={!!busy || !connection?.connected} on:click={() => syncExports('references')}>Sync references and syllabus</button>
      <dl class="grid gap-2 text-sm">
        {#each Object.entries(syncTimes) as [name, time]}
          <div><dt class="font-medium capitalize">{name}</dt><dd>{showTime(time)}</dd></div>
        {:else}
          <div><dt>Last successful sync</dt><dd>No Drive sync recorded yet.</dd></div>
        {/each}
      </dl>
    </section>
  {/if}
</dialog>
