import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const base = 'http://127.0.0.1:8080/workspaces/english-notes/';
const browser = await chromium.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });

try {
  for (const width of [390, 1280]) {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    page.setDefaultTimeout(12_000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(base);
    await page.getByRole('button', { name: 'Speaking', exact: true }).click();
    await page.getByRole('button', { name: 'ChatGPT Voice Practice', exact: true }).click();
    const modal = page.getByRole('dialog', { name: 'ChatGPT Voice Practice' });
    await modal.getByText('Google Drive disconnected', { exact: true }).waitFor();
    const topic = 'Probability of default - browser ' + width;
    await modal.getByLabel('Learning topic').fill(topic);
    await modal.getByLabel('Speaking objective').fill('Explain probability of default');
    await modal.getByRole('button', { name: 'Prepare ChatGPT Voice Session' }).click();
    const key = (await modal.getByText(/^Session ID /).textContent()).slice('Session ID '.length);
    assert.match(key, /^[0-9a-f-]{36}$/);
    assert.match(await modal.getByLabel('Context to paste into ChatGPT').inputValue(), /Explain probability of default/);
    assert(await modal.getByRole('button', { name: 'Sync Context to Google Drive' }).isDisabled());
    assert(await modal.evaluate(node => node.scrollWidth <= node.clientWidth + 1));

    const before = await (await page.request.get(base + 'api/sessions/stats')).json();
    await modal.getByRole('button', { name: 'Import result', exact: true }).click();
    const report = {
      schema_version: '1.0', session_id: key, provider: 'ChatGPT', mode: 'voice', topic,
      questions_and_answers: [{ question: 'What is PD?', original_answer: 'PD are the chance of default.',
        corrected_answer: 'PD is the probability of default.', english_feedback: 'Use is for PD.' }],
      review_topics: ['Probability of default'],
    };
    await modal.getByLabel('Or paste the JSON session report').fill(JSON.stringify(report));
    await modal.getByRole('button', { name: 'Import ChatGPT Learning Result' }).click();
    await modal.getByText('Result ready for review.').waitFor();
    await modal.getByLabel('Original spoken answer').fill('PD are my estimated chance of default.');
    await modal.getByLabel('Actual study duration').selectOption('new');
    await modal.getByLabel('Confirm actual unrecorded minutes').fill('7');
    await modal.getByRole('button', { name: 'Confirm & Save to Practice Journal' }).click();
    await modal.getByText('Imported successfully to Practice Journal.').waitFor();
    const journal = await (await page.request.get(base + 'api/practice', { params: { topic } })).json();
    const after = await (await page.request.get(base + 'api/sessions/stats')).json();
    assert.equal(journal.items.length, 1);
    assert.match(journal.items[0].content, /PD are my estimated chance/);
    assert.equal(after.total_minutes - before.total_minutes, 7);
    assert.deepEqual(errors, []);
    await page.close();
    console.log(`${width}px: prepare, review, edit and save through the actual app and API`);
  }
} finally {
  await browser.close();
}
