const { chromium } = require('playwright');
const fails = []; const check = (n, c, extra='') => { console.log((c?'OK  ':'FAIL')+' '+n+(c?'':' '+extra)); if(!c) fails.push(n); };
(async () => {
  const b = await chromium.launch(); const ctx = await b.newContext({ viewport:{width:1500,height:1000} }); const pg = await ctx.newPage();
  const errs=[]; pg.on('pageerror',e=>errs.push('pageerror '+e.message)); pg.on('console',m=>m.type()==='error'&&errs.push('console '+m.text()));
  pg.on('dialog', d=>d.accept());
  await pg.goto('http://localhost:8000/');
  const as = async u => { await pg.selectOption('[data-testid=user-select]', u); await pg.waitForTimeout(500); };
  const go = async t => { await pg.click(`header nav >> text=${t}`); await pg.waitForTimeout(500); };
  const T = id => pg.locator(`[data-testid=${id}]`);
  const txt = async id => (await T(id).allTextContents()).join('|');

  // ---------- admin: справочники
  await as('admin'); await go('Администрирование'); await T('admin-catalogs').click(); await pg.waitForTimeout(500);
  // currency
  await T('cat-currencies').click(); await pg.waitForTimeout(400);
  await T('cat-add').click(); await T('cat-f-code').fill('EUR'); await T('cat-f-iso_numeric').fill('978'); await T('cat-f-name').fill('Euro'); await T('cat-save').click(); await pg.waitForTimeout(500);
  check('currency created', (await txt('cat-row')).includes('EUR'), await txt('error'));
  // account EUR (currency select)
  await T('cat-accounts').click(); await pg.waitForTimeout(400); await T('cat-add').click();
  await T('cat-f-number').fill('1003'); await T('cat-f-name').fill('Касса EUR'); await T('cat-f-currency').selectOption('EUR'); await T('cat-save').click(); await pg.waitForTimeout(500);
  check('account created', (await txt('cat-row')).includes('1003'), await txt('error'));
  // rate
  await T('cat-rates').click(); await pg.waitForTimeout(400); await T('cat-add').click();
  const today = new Date().toISOString().slice(0,10);
  await T('cat-f-rate_date').fill(today); await T('cat-f-currency').selectOption('EUR'); await T('cat-f-buy').fill('64'); await T('cat-f-sell').fill('66'); await T('cat-f-cross').fill('65'); await T('cat-save').click(); await pg.waitForTimeout(500);
  check('rate created', (await txt('cat-row')).includes('EUR'), await txt('error'));
  // field set + def
  await T('cat-field_sets').click(); await pg.waitForTimeout(400); await T('cat-add').click(); await T('cat-f-name').fill('Тестовый набор'); await T('cat-save').click(); await pg.waitForTimeout(500);
  check('field set created', (await txt('cat-row')).includes('Тестовый набор'), await txt('error'));
  await T('cat-field_defs').click(); await pg.waitForTimeout(400); await T('cat-add').click(); await pg.waitForTimeout(600);
  const opts = await T('cat-f-set_id').locator('option').allTextContents(); check('field set offered in select', opts.some(o=>o.includes('Тестовый набор')), opts.join(','));
  await T('cat-f-set_id').selectOption({ label: opts.find(o=>o.includes('Тестовый набор')) }); await T('cat-f-name').fill('ref'); await T('cat-f-label').fill('Референс'); await T('cat-f-regex').fill('\\d{3}');
  await T('cat-f-required').check(); await T('cat-save').click(); await pg.waitForTimeout(500);
  check('field def created', (await txt('cat-row')).includes('Референс'), await txt('error'));
  // tran code 601 with field set
  await T('cat-tran_codes').click(); await pg.waitForTimeout(400); await T('cat-add').click(); await pg.waitForTimeout(600);
  await T('cat-f-code').fill('601'); await T('cat-f-description').fill('Покупка EUR'); await T('cat-f-dr_rule').fill('1003'); await T('cat-f-cr_rule').fill('1001');
  const fo = await T('cat-f-field_set_id').locator('option').allTextContents(); await T('cat-f-field_set_id').selectOption({ label: fo.find(o=>o.includes('Тестовый набор')) });
  await T('cat-save').click(); await pg.waitForTimeout(500);
  check('tran code created', (await txt('cat-row')).includes('601'), await txt('error'));
  // validation error shown
  await T('cat-add').click(); await T('cat-f-code').fill('602'); await T('cat-f-description').fill('Плохой'); await T('cat-f-dr_rule').fill('re:(['); await T('cat-f-cr_rule').fill('1001'); await T('cat-save').click(); await pg.waitForTimeout(400);
  check('validation error visible', (await txt('error')).includes('регуляр'), await txt('error'));
  await pg.click('text=Отмена'); 
  // search
  await T('cat-search').fill('EUR'); await pg.waitForTimeout(600); check('search filters', (await T('cat-row').count())===1, String(await T('cat-row').count()));
  await T('cat-search').fill('zzzz'); await pg.waitForTimeout(600); check('search empty', (await T('cat-row').count())===0);
  await T('cat-search').fill(''); await pg.waitForTimeout(600);
  // users: assign 601 to olga
  await T('cat-users').click(); await pg.waitForTimeout(500);
  for (const who of ['olga','boris']) {
    await T('cat-search').fill(who); await pg.waitForTimeout(600);
    await T('cat-edit').first().click(); await pg.waitForTimeout(300); const cur = await T('cat-f-tran_codes').inputValue(); await T('cat-f-tran_codes').fill(cur + ', 601'); await T('cat-save').click(); await pg.waitForTimeout(600);
    check('user '+who+' updated', (await txt('cat-row')).includes('601'), await txt('error'));
  }
  await pg.screenshot({path:'12-users.png'});
  // add new user
  await T('cat-search').fill(''); await pg.waitForTimeout(500); await T('cat-add').click();
  await T('cat-f-username').fill('newbie'); await T('cat-f-full_name').fill('Новичок Тест'); await T('cat-f-department').fill('Manila Central'); await T('cat-f-role').selectOption('maker');
  await T('cat-f-limit_php').fill('9000'); await T('cat-f-tran_codes').fill('101,102'); await T('cat-f-account_rules').fill('1*,2*'); await T('cat-save').click(); await pg.waitForTimeout(600);
  check('new user created', (await txt('cat-row')).includes('newbie'), await txt('error'));

  // ---------- мейкер видит новый код и использует его
  await as('olga'); await go('Экран проводок');
  const tops = await T('tran-select').locator('option').allTextContents(); check('new tran code visible to olga', tops.some(o=>o.startsWith('601')), tops.join(','));
  await T('tran-select').selectOption('601'); await pg.waitForTimeout(600);
  check('2 legs shown', (await T('leg').count())===2);
  check('extra field required marker', await pg.locator('label.req', {hasText:'Референс'}).count()===1);
  const gls = T('gl-select'); await gls.nth(0).selectOption({index:1}); await gls.nth(1).selectOption({index:1});
  const am = T('amount'); await am.nth(0).fill('100'); await am.nth(1).fill('6500');
  await T('submit').click(); await pg.waitForTimeout(700); check('required extra enforced', (await txt('error')).includes('Референс')||(await txt('error')).length>0, await txt('error'));
  await T('extra-ref').fill('123'); await T('submit').click(); await pg.waitForTimeout(800);
  check('EUR posting sent', /передана в CBS|отправлена на проверку/.test(await txt('result')), await txt('error')+await txt('result'));
  await pg.screenshot({path:'13-eur-posting.png'});

  // ---------- новый пользователь
  await as('newbie'); await go('Экран проводок'); check('new user can open posting screen', (await T('tran-select').locator('option').count())===3);

  // ---------- проводка новичка → чекер → подтверждение → реверсал
  await as('igor'); await go('Экран проводок'); await T('client-search').fill('Maria'); await pg.waitForTimeout(600); await T('client-hit').first().click(); await pg.waitForTimeout(500);
  await T('tran-select').selectOption('102'); await pg.waitForTimeout(600);
  const gl0 = T('gl-select'); await gl0.first().selectOption({index:1}); const am2 = T('amount'); for (let i=0;i<await am2.count();i++) await am2.nth(i).fill('250');
  await pg.waitForTimeout(500);
  if (await T('pm-select').count()) await T('pm-select').selectOption({index:1});
  await T('purpose').fill('Тест внесения'); await T('submit').click(); await pg.waitForTimeout(800);
  check('novice posting to review', (await txt('result')).includes('на проверку'), await txt('error')+await txt('result'));
  await as('boris'); await go('Очередь задач'); await T('tab-review').click(); await pg.waitForTimeout(500);
  check('checker sees task', (await T('queue-row').count())>=1); check('bell dot', (await T('bell-dot').count())===1);
  await T('queue-row').first().click(); await pg.waitForTimeout(500); await T('act-open').click(); await pg.waitForTimeout(500);
  await T('chat-text').fill('Уточните назначение'); await T('act-reject').click(); await pg.waitForTimeout(600);
  check('rejected', (await txt('status')).includes('Отклонено'), await txt('error'));
  await as('igor'); await go('Очередь задач'); await T('queue-row').first().click(); await pg.waitForTimeout(500);
  check('maker sees rejection comment', (await txt('comment')).includes('Уточните'));
  await pg.click('text=Править'); await pg.waitForTimeout(700);
  check('edit form shows checker comment', (await txt('checker-comment')).includes('Уточните'));
  check('edit keeps both legs', (await T('leg').count())===2, String(await T('leg').count()));
  await T('purpose').fill('Исправлено'); await T('submit').click(); await pg.waitForTimeout(800);
  check('resubmitted', (await txt('result')).includes('на проверку'), await txt('error')+await txt('result'));
  await as('boris'); await go('Очередь задач'); await T('queue-row').first().click(); await pg.waitForTimeout(400); await T('act-open').click(); await pg.waitForTimeout(400); await T('act-approve').click(); await pg.waitForTimeout(800);
  check('approved & transferred', (await txt('status')).includes('Передано'), await txt('error'));
  await as('igor'); await go('Реверсал'); await T('rev-search').click(); await pg.waitForTimeout(600);
  check('reversal list has item', (await T('rev-do').count())>=1);
  await T('rev-do').first().click(); await pg.waitForTimeout(700);
  check('reversal card opened', (await txt('status')).includes('Подготовлено'));
  await T('pm-select').selectOption({index:1}).catch(()=>{}); await T('act-submit').click(); await pg.waitForTimeout(800);
  check('reversal submitted', (await txt('status')).includes('На проверке')||(await txt('status')).includes('Передано'), await txt('error'));

  // ---------- admin: API-методы
  await as('admin'); await go('Администрирование'); await T('admin-api').click(); await pg.waitForTimeout(500);
  await T('api-new').click(); await T('api-id').fill('CBS_UI_TEST'); await T('api-name').fill('UI тест'); await T('api-save').click(); await pg.waitForTimeout(600);
  check('api method created', (await T('api-row').allTextContents()).join().includes('CBS_UI_TEST'), await txt('error'));
  await T('api-template').fill('{"a": {{unknown}}}'); await T('api-save').click(); await pg.waitForTimeout(500); check('bad template rejected', (await txt('error')).includes('unknown'), await txt('error'));
  await T('api-template').fill('{"a": "{{idempotency_key}}"}'); await T('api-test').click(); await pg.waitForTimeout(800);
  check('test runs', (await T('api-result').count())===1, await txt('error'));
  await T('api-delete').click(); await pg.waitForTimeout(600); check('api method deleted', !(await T('api-row').allTextContents()).join().includes('CBS_UI_TEST'), await txt('error'));
  // settings
  await T('admin-settings').click(); await pg.waitForTimeout(500);
  await T('set-novice').fill('0.9'); await T('set-save').click(); await pg.waitForTimeout(500); check('settings validation', (await txt('error')).includes('новичка'), await txt('error'));
  await T('set-novice').fill('0'); await T('set-filter').fill('tran_code = '); await T('set-save').click(); await pg.waitForTimeout(500); check('bad filter rejected', (await txt('error')).length>0, await txt('error'));
  await T('set-filter').fill('tran_code = 301'); await T('set-save').click(); await pg.waitForTimeout(500); check('settings saved', (await txt('msg')).includes('Сохранено'), await txt('error'));
  await T('auto-reject').click(); await pg.waitForTimeout(500); check('auto reject runs', (await txt('msg')).includes('Автоотклонено'));
  await T('admin-audit').click(); await pg.waitForTimeout(500); check('audit rows', (await pg.locator('[data-testid=audit] tbody tr').count())>10);
  await T('audit-search').fill('catalog.create'); await pg.waitForTimeout(300); check('audit search', (await pg.locator('[data-testid=audit] tbody tr').count())>3);

  // ---------- удаление через UI
  await T('admin-catalogs').click(); await pg.waitForTimeout(500); await T('cat-tran_codes').click(); await pg.waitForTimeout(400); await T('cat-search').fill('601'); await pg.waitForTimeout(500);
  await T('cat-delete').first().click(); await pg.waitForTimeout(500); check('used tran code not deleted', (await txt('error')).includes('Нельзя удалить'), await txt('error'));
  await T('cat-users').click(); await pg.waitForTimeout(400); await T('cat-search').fill('newbie'); await pg.waitForTimeout(500); await T('cat-delete').first().click(); await pg.waitForTimeout(500);
  check('unused user deleted', (await T('cat-row').count())===0, await txt('error'));
  // администрирование видит только админ
  await as('carl'); check('controller has no Администрирование menu', (await pg.locator('header nav >> text=Администрирование').count())===0);
  await as('olga'); check('maker has no admin menu', (await pg.locator('header nav >> text=Администрирование').count())===0 && (await pg.locator('header nav >> text=Журнал аудита').count())===0);
  await as('admin'); check('admin has menu', (await pg.locator('header nav >> text=Администрирование').count())===1);
  console.log('\nERRS', errs.filter(e=>!e.includes('403')&&!e.includes('422')&&!e.includes('409')&&!e.includes('404')));
  console.log('FAILS', fails); await b.close();
})();
