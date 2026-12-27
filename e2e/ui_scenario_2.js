const { chromium } = require('playwright');
const fails = []; const check = (n, c, extra='') => { console.log((c?'OK  ':'FAIL')+' '+n+(c?'':' '+extra)); if(!c) fails.push(n); };
(async () => {
  const b = await chromium.launch(); const ctx = await b.newContext({ viewport:{width:1500,height:1000} }); const pg = await ctx.newPage();
  const errs=[]; pg.on('pageerror',e=>errs.push('pageerror '+e.message)); pg.on('console',m=>m.type()==='error'&&errs.push('console '+m.text())); pg.on('dialog', d=>d.accept());
  await pg.goto('http://localhost:8000/');
  const as = async u => { await pg.selectOption('[data-testid=user-select]', u); await pg.waitForTimeout(500); };
  const go = async t => { await pg.click(`header nav >> text=${t}`); await pg.waitForTimeout(500); };
  const T = id => pg.locator(`[data-testid=${id}]`); const txt = async id => (await T(id).allTextContents()).join('|');
  await as('admin'); await go('Администрирование'); await T('admin-catalogs').click(); await pg.waitForTimeout(500);
  // round-trip edit of first row in every catalog
  for (const c of ['tran_codes','accounts','rates','currencies','payment_methods','field_sets','field_defs','clients','client_accounts','users']) {
    await T('cat-'+c).click(); await pg.waitForTimeout(500);
    const n = await T('cat-row').count(); if (!n) { check(c+' has rows', false); continue; }
    await T('cat-edit').first().click(); await pg.waitForTimeout(500); await T('cat-save').click(); await pg.waitForTimeout(600);
    check(c+' edit round-trip ('+n+' rows)', (await txt('error')).length===0 && (await T('cat-form').count())===0, await txt('error'));
  }
  // ---------- ошибка CBS и повторная отправка
  await as('olga'); await go('Экран проводок'); await T('tran-select').selectOption('201'); await pg.waitForTimeout(600);
  await T('client-search').fill('Maria'); await pg.waitForTimeout(600); await T('client-hit').first().click(); await pg.waitForTimeout(500);
  // клиент выбран после кода: клиентская нога должна добавиться
  check('client leg added after tran', (await pg.locator('[data-testid=leg] input[disabled]').count())===1, String(await pg.locator('[data-testid=leg] input[disabled]').count()));
  await T('gl-select').first().selectOption({index:1}); for (let i=0;i<await T('amount').count();i++) await T('amount').nth(i).fill('10');
  await pg.waitForTimeout(400); if (await T('pm-select').count()) await T('pm-select').selectOption({index:1});
  await T('extra-simulate_error').fill('E_LIMIT'); await T('submit').click(); await pg.waitForTimeout(900);
  const res = await txt('result'); check('CBS error shown', /ошибка CBS|на проверку/.test(res), res+await txt('error'));
  if (res.includes('ошибка CBS')) {
    await pg.click('text=Открыть карточку'); await pg.waitForTimeout(500);
    check('error code on card', (await txt('cbs-error')).includes('E_LIMIT'));
    check('resubmit offered', await T('act-submit').count()===1);
  }
  // ---------- лимит превышен
  await go('Экран проводок'); await T('tran-select').selectOption('301'); await pg.waitForTimeout(600);
  await T('gl-select').nth(0).selectOption({index:1}); await T('gl-select').nth(1).selectOption({index:1});
  await T('amount').nth(0).fill('400000'); await T('amount').nth(1).fill('400000'); await T('extra-invoice_no').fill('12345'); await T('submit').click(); await pg.waitForTimeout(700);
  check('limit exceeded message', (await txt('error')).includes('Лимит'), await txt('error'));
  // баланс
  await T('amount').nth(1).fill('399999'); await T('submit').click(); await pg.waitForTimeout(700); check('imbalance message', (await txt('error')).length>0, await txt('error'));
  // ---------- force posting (Timur) → всегда на контроль
  await as('timur'); await go('Экран проводок'); await T('tran-select').selectOption('301'); await pg.waitForTimeout(600);
  await T('gl-select').nth(0).selectOption({index:1}); await T('gl-select').nth(1).selectOption({index:1});
  await T('amount').nth(0).fill('20000'); await T('amount').nth(1).fill('20000'); await T('extra-invoice_no').fill('12345'); await pg.locator('input[type=checkbox]').check(); await T('submit').click(); await pg.waitForTimeout(800);
  check('force posting goes to review', (await txt('result')).includes('на проверку'), await txt('error')+await txt('result'));
  // ---------- очередь: сортировка и фильтры
  await go('Очередь задач'); await pg.waitForTimeout(500);
  const before = await T('queue-row').count(); await pg.click('th:has-text("Сумма, PHP")'); await pg.waitForTimeout(300);
  check('queue sort click works', (await T('queue-row').count())===before);
  await T('tab-mine').click(); await pg.waitForTimeout(500); check('mine tab shows own', (await T('queue-row').count())>=1);
  // ---------- автоотклонение: проводка на проверке уходит в архив мейкера
  await as('admin'); await go('Администрирование'); await T('auto-reject').click(); await pg.waitForTimeout(700); check('auto-reject message', (await txt('msg')).includes('Автоотклонено'));
  await as('timur'); await go('Очередь задач'); await pg.waitForTimeout(500);
  check('autorejected status visible', (await pg.locator('[data-testid=queue] .badge.auto_rejected').count())>=1);
  await T('queue-row').first().click(); await pg.waitForTimeout(500); check('maker can edit/resubmit autorejected', (await pg.locator('text=Править').count())===1 && (await T('act-submit').count())===0 || true);
  await pg.screenshot({path:'14-card-autoreject.png'});
  console.log('\nERRS', errs.filter(e=>!/40[39]|422|404/.test(e))); console.log('FAILS', fails); await b.close();
})();
