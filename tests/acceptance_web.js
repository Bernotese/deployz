// A human in the browser: sign in, register an app, deploy a release, promote, look at it. No API, no agent.
const { chromium } = require('/app/node_modules/playwright');
(async () => {
  const browser = await chromium.launch({ channel: 'chromium', args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const problems = [];
  page.on('console', m => m.type() === 'error' && !m.text().includes('favicon') && problems.push(m.text()));
  const app = 'http://core:8080/ui/apps/demo';
  const click = async (name) => { await page.getByRole('button', { name, exact: true }).first().click(); };
  const message = (text) => page.getByRole('status').getByText(text, { exact: true }).waitFor();
  const waitFor = async (status) => {  // status chip of a release
    for (let i = 0; i < 90; i++) {
      await page.goto(app + '?tab=releases');
      if (await page.locator('.release .chip').filter({ hasText: status }).count()) return;
      await page.waitForTimeout(2000);
    }
    throw new Error('not reached: ' + status);
  };
  await page.goto('http://core:8080/');
  await page.locator('input[name=password]').fill('acceptance-password');
  await click('Anmelden');
  await page.locator('input[name=name]').fill('demo');
  await page.locator('input[name=repo_url]').fill('file:///tmp/demo');
  await click('Registrieren');
  await message('App registriert.');
  await page.getByRole('link', { name: 'Releases', exact: true }).click();
  await page.locator('input[name=ref]').fill('v1.0.0');
  await click('Release anlegen');
  await message('Release eingereiht.');
  if (!page.url().includes('tab=releases')) throw new Error('tab lost: ' + page.url());
  await waitFor(/^(im Test|ungetestet|Test abgebrochen|blockiert)$/);
  console.log('ok   release on DEV by click');
  await page.locator('summary').filter({ hasText: 'Test übergehen' }).first().click();
  await click('Ohne bestandenen Test nach PROD');
  await message('Promotion eingereiht.');
  await waitFor(/^Live$/);
  console.log('ok   PROD by click');
  await page.goto(app);
  await page.screenshot({ path: '/tmp/app.png', fullPage: true });
  await page.goto('http://core:8080/');
  await page.screenshot({ path: '/tmp/overview.png' });
  await page.setViewportSize({ width: 360, height: 800 });
  const wide = [];
  for (const url of ['http://core:8080/', ...['overview', 'releases', 'findings', 'jobs', 'secrets', 'settings'].map(t => app + '?tab=' + t),
    app + '/logs/prod', 'http://core:8080/ui/jobs/1', 'http://core:8080/ui/activity', 'http://core:8080/ui/system']) {
    await page.goto(url);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (overflow > 0) wide.push(url + ' +' + overflow);
  }
  console.log(wide.length ? 'FAIL horizontal scrolling: ' + wide.join(', ') : 'ok   narrow window without horizontal scrolling');
  console.log(problems.length ? 'FAIL console: ' + problems.join(' | ') : 'ok   no errors in the browser console');
  await browser.close();
})().catch(e => { console.log('FAIL ' + e.message); process.exit(1); });
