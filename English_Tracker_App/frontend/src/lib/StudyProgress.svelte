<script>
  import { apiUrl, requestJson } from '../practice.js';

  export let practice;
  export let savePage;
  export let resume;
  export let available;
  export let books;
  const tabs = ['Today', 'Mistake bank', 'Mock interview', 'Speaking progress', 'Reading progress'];
  const roles = {
    'Credit Risk Analyst': [
      'Tell me about a portfolio you monitored. Which early warning signal did you track, and why?',
      'Delinquency rose in new loans. How would you separate a change in customer mix from a policy effect?',
      'How would you explain a proposed change to the credit cut-off to a sales manager?'
    ],
    'Data Analyst': [
      'Describe a business question you answered with data. How did you define success?',
      'A dashboard shows double the expected revenue after a join. How would you investigate?',
      'How would you explain uncertainty in an experiment to a stakeholder who needs a decision today?'
    ],
    'Credit Risk Manager': [
      'How would you translate risk appetite into a lending policy your team can monitor?',
      'Growth is above plan but early arrears are rising. What would you review before changing policy?',
      'Tell me about a disagreement with a commercial leader. How did you reach a decision and follow up?'
    ]
  };
  let dialog, data, tab = tabs[0], busy = false, error = '', message = '';
  let kind = 'Grammar', original = '', improved = '', book = 'anderson', page = 1;
  let role = Object.keys(roles)[0];
  let answers = [null, null], requestIds = [0, 0];
  let revealed = false, showAll = false;
  const url = '/study-progress';
  const send = (path, method, value) => requestJson(url + path, {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value)
  });
  $: due = data?.cards.filter(c => c.due <= data.today) || [];
  $: next = due[0];
  $: notes = data?.cards.filter(c => tab === tabs[4] ? c.book === book : !c.book) || [];
  $: question = next ? (next.kind === 'Grammar' ? 'Correct this sentence and use it in a new example. '
    : next.kind === 'Vocabulary' ? 'Define the term and use it in a work situation. '
    : 'Explain this passage in your own words. ') + next.original
    : 'Explain one important idea from your latest study session. Include a practical example and one limitation.';
  async function refresh() {
    data = await requestJson(url);
    revealed = false;
  }
  async function perform(work) {
    if (busy) return;
    error = message = '';
    busy = true;
    try { await work(); }
    catch (e) { error = e.message; }
    finally { busy = false; }
  }
  export function open(section = tabs[0], seed = {}) {
    tab = section;
    kind = seed.kind || 'Grammar';
    if (seed.original !== undefined) {
      original = seed.original.slice(0, 4000);
      improved = (seed.improved || '').slice(0, 4000);
    }
    if (seed.book) book = seed.book;
    data = null;
    showAll = false;
    answers = [null, null];
    dialog.showModal();
    perform(async () => {
      await refresh();
      page = seed.page || data.positions[book] || 1;
    });
  }
  function launch(skill, title, prompt, interview = false) {
    if (practice(skill, title, prompt, interview)) dialog.close();
  }
  async function store() {
    await perform(async () => {
      const reading = tab === tabs[4];
      await send('/cards', 'POST', {kind: reading ? 'Reading' : kind, original, improved,
        position: reading ? { book, page } : null});
      original = improved = '';
      await refresh();
      message = 'Saved for review.';
    });
  }
  function review(card, remembered) {
    perform(async () => {
      const result = await send('/cards/' + card.id, 'PUT', { version: card.version, remembered });
      await refresh();
      message = 'Next review on ' + result.due + '.';
    });
  }
  async function compare(index, id) {
    const generation = ++requestIds[index];
    answers[index] = null;
    if (!id) return;
    try {
      const result = await requestJson(url + '/speaking/' + id);
      if (generation === requestIds[index]) answers[index] = result;
    } catch (e) { error = e.message; }
  }
  function choose(section) {
    tab = section;
    error = message = '';
    showAll = false;
    if (tab === tabs[4]) page = data.positions[book] || 1;
    if (tab === tabs[3]) [1, 0].forEach((n, i) => compare(i, data.speaking[n]?.id));
  }
</script>

<dialog class="ui-dialog progress-dialog" aria-labelledby="personal-progress-title" bind:this={dialog}>
  <div class="ui-dialog-header">
    <h2 id="personal-progress-title" class="ui-dialog-title">My progress</h2>
    <button type="button" class="ui-button ui-quiet" on:click={() => dialog.close()}>Close</button>
  </div>
  {#if data}
    <div class="ui-actions my-4" role="group" aria-label="Learning tools">
      {#each tabs as label}
        <button class="ui-button" class:ui-primary={label === tab} disabled={busy}
          aria-pressed={label === tab} on:click={() => choose(label)}>{label}</button>
      {/each}
    </div>
  {/if}
  {#if busy}<p role="status">Updating…</p>{/if}
  {#if error}<p role="alert" class="text-rose-200">{error}</p>{/if}
  {#if message}<p role="status" class="text-teal-200">{message}</p>{/if}
  {#if data && tab === tabs[0]}
    <section class="grid gap-3">
      <h3 class="ui-title">Today's practice · {data.skill}</h3>
      <p>Completed in seven days · Speaking {data.counts.Speaking || 0} · Writing {data.counts.Writing || 0}</p>
      <p class="text-slate-300">{due.length} due for review. Start with the less practised skill and revisit recurring mistakes first.</p>
      <article class="grid gap-3 rounded-lg border border-slate-700 p-4">
        {#if next}<strong class="text-teal-200">{next.kind} · seen {next.occurrences}×</strong>{/if}
        <p>{question}</p>
        <div class="ui-actions">
          <button class="ui-button ui-primary" on:click={() => launch(data.skill, 'Adaptive practice', question)}>Start {data.skill}</button>
          {#if next}<button class="ui-button" on:click={() => revealed = !revealed}>{revealed ? 'Hide' : 'Show'} answer</button>{/if}
        </div>
        {#if next && revealed}
          <p>{next.improved}</p>
          {@render controls(next)}
        {/if}
      </article>
    </section>
  {:else if data && (tab === tabs[1] || tab === tabs[4])}
    {@const reading = tab === tabs[4]}
    {#if reading}
      <div class="flex flex-wrap items-end gap-2">
        <label class="ui-label">Book
          <select class="ui-input" value={book} on:change={e => {
            book = e.currentTarget.value; page = data.positions[book] || 1;
          }}>
            {#each Object.entries(books) as [id, name]}<option value={id}>{name}</option>{/each}
          </select>
        </label>
        <label class="ui-label">PDF page<input class="ui-input w-28" type="number" min="1" bind:value={page} /></label>
        <button class="ui-button" disabled={busy || !page} on:click={() => perform(async () => {
          await savePage(book, page); await refresh(); message = 'Page saved.';
        })}>Save page</button>
        {#if available?.[book] && data.positions[book]}
          <button class="ui-button" on:click={() => { if (resume(book, data.positions[book])) dialog.close(); }}>Resume p. {data.positions[book]}</button>
        {/if}
      </div>
      <p class="my-2 text-sm text-slate-300">Study reader saves automatically. Enter your page here when using Browser PDF.</p>
    {/if}
    <form on:submit|preventDefault={store} class="my-3 grid gap-3">
      {#if !reading}
        <label class="ui-label">Category<select class="ui-input" bind:value={kind}><option>Grammar</option><option>Vocabulary</option></select></label>
      {/if}
      <label class="ui-label">{reading ? 'Book quote' : 'Original sentence or word'}
        <textarea class="ui-input" maxlength="4000" rows="2" required bind:value={original}></textarea>
      </label>
      <label class="ui-label">{reading ? 'Concept to review and explanation' : 'Correction or meaning'}
        <textarea class="ui-input" maxlength="4000" rows="2" required bind:value={improved}></textarea>
      </label>
      <button class="ui-button ui-primary justify-self-start" disabled={busy || !original.trim() || !improved.trim()}>{reading ? 'Save reading note' : 'Save to bank'}</button>
    </form>
    <h3 class="ui-title">{notes.length} saved · {notes.filter(n => !n.streak).length} to practise</h3>
    {#each notes.slice(0, showAll ? notes.length : 20) as item (item.id)}
      <details class="ui-details rounded-lg border-b border-slate-700">
        <summary>{reading ? 'p. ' + item.page : item.kind} · {item.original.slice(0, 100)} · {item.occurrences}×</summary>
        <p class="whitespace-pre-wrap">{item.original}</p>
        <p class="my-2 whitespace-pre-wrap text-teal-200">{item.improved}</p>
        <p class="mb-2 text-sm">Review {item.due} · {item.streak} successful recalls</p>
        {#if item.due <= data.today}{@render controls(item)}{/if}
      </details>
    {/each}
    {#if notes.length > 20 && !showAll}<button class="ui-button" on:click={() => showAll = true}>Show all</button>{/if}
  {:else if data && tab === tabs[2]}
    <label class="ui-label">Interview role
      <select class="ui-input" bind:value={role}>
        {#each Object.keys(roles) as title}<option>{title}</option>{/each}
      </select>
    </label>
    <p class="my-3 text-sm text-slate-300">Answer in English using a fictional example. Record or type your response and save it in the Journal. Return for the next question.</p>
    {#each roles[role] as prompt, i}
      <article class="grid gap-2 border-t border-slate-700 py-3">
        <p>{i + 1}. {prompt}</p>
        <button class="ui-button justify-self-start" on:click={() => launch('Speaking', role, prompt, true)}>Answer question {i + 1}</button>
      </article>
    {/each}
  {:else if data && tab === tabs[3]}
    <p class="mb-3 text-sm">Compare up to two responses from your last 100 completed speaking entries. Audio plays only for saved recordings.</p>
    {#if !data.speaking.length}<p>Save your first Speaking exercise to start comparing.</p>
    {:else}
      <div class="grid gap-4 sm:grid-cols-2">
        {#each [0,1] as index}
          {@const answer = answers[index]}
          <section class="grid min-w-0 content-start gap-3">
            <label class="ui-label">Response {index + 1}
              <select class="ui-input w-full min-w-0" value={answer?.id || ''} on:change={e => compare(index, e.currentTarget.value)}>
                <option value="">Choose a response</option>
                {#each data.speaking as item}
                  <option value={item.id}>{item.date.slice(0,16)} · {item.topic} · {item.prompt}</option>
                {/each}
              </select>
            </label>
            {#if answer}
              <p class="text-teal-200">{answer.prompt}</p>
              <p class="whitespace-pre-wrap">{answer.original}</p>
              {#if answer.revision}<p class="whitespace-pre-wrap">Retry · {answer.revision}</p>{/if}
              {#each answer.recordings as attempt}
                <audio controls preload="none" aria-label={'Response ' + (index + 1) + ', attempt ' + attempt}
                  class="w-full" src={apiUrl + '/tutor/practice/' + answer.id + '/audio/' + attempt}></audio>
              {/each}
              {#if answer.feedback}<details class="ui-details"><summary>Feedback</summary><p class="whitespace-pre-wrap">{answer.feedback}</p></details>{/if}
            {/if}
          </section>
        {/each}
      </div>
    {/if}
  {/if}
</dialog>

{#snippet controls(card)}
  <div class="ui-actions mb-3">
    <button class="ui-button" disabled={busy} on:click={() => review(card, false)}>Review again</button>
    <button class="ui-button ui-primary" disabled={busy} on:click={() => review(card, true)}>Remembered</button>
  </div>
{/snippet}

<style>
  .progress-dialog { width: min(56rem, 94vw); overflow-wrap: anywhere; }
  .progress-dialog .ui-label { min-width: 0; }
  .progress-dialog input, .progress-dialog select { max-width: 100%; }
</style>
