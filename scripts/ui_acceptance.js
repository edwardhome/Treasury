async (page) => {
  const results=[],errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  const check=(name,pass,detail)=>results.push({name,status:pass?'PASS':'FAIL',detail});
  const base='http://127.0.0.1:59123';
  await page.goto(base+'/portfolio/');
  if(!await page.evaluate(()=>JSON.parse(document.querySelector('#report-data').textContent).synthetic))throw Error('Screenshots require synthetic data');
  for(const [width,height] of [[320,700],[390,844],[768,1024],[1440,900],[1920,1080]]){
    await page.setViewportSize({width,height});
    for(const section of ['overview','assets','ledger','cashflow','management']){
      await page.goto(base+'/portfolio/#'+section);
      const dimensions=await page.evaluate(()=>({document:document.documentElement.scrollWidth,viewport:innerWidth}));
      check('viewport '+width+' '+section,dimensions.document<=width,dimensions);
    }
  }
  await page.setViewportSize({width:390,height:844});await page.goto(base+'/portfolio/');
  let count=await page.evaluate(()=>[...document.querySelectorAll('.asset-fixed .asset-row')].filter(r=>r.getBoundingClientRect().bottom<=document.querySelector('.bottomnav').getBoundingClientRect().top).length);
  check('390 overview three complete rows',count>=3,count);await page.screenshot({path:'outputs/treasury-mobile-overview.png'});
  await page.locator('.bottomnav a[href="#assets"]').click();await page.waitForFunction(()=>document.querySelector('#page-label').textContent==='資產');
  count=await page.evaluate(()=>[...document.querySelectorAll('.asset-fixed .asset-row')].filter(r=>r.getBoundingClientRect().bottom<=document.querySelector('.bottomnav').getBoundingClientRect().top).length);
  check('390 assets seven complete rows',count>=7,count);await page.screenshot({path:'outputs/treasury-mobile-assets.png'});
  await page.locator('[data-action="group"][data-value="1"]').click();await page.waitForTimeout(250);
  const left=await page.locator('.asset-scroll').evaluate(e=>e.scrollLeft);check('column group button scrolls common container',left>150,left);
  await page.locator('#search').fill('曙光');await page.locator('.asset-fixed .asset-row').first().click();check('full asset detail opens',await page.locator('#detail-heading').innerText()==='曙光半導體');
  await page.keyboard.press('Escape');check('return preserves search',await page.locator('#search').inputValue()==='曙光');check('return preserves group',await page.locator('.asset-scroll').evaluate(e=>e.scrollLeft)>150);
  await page.locator('#search').fill('');await page.locator('.asset-scroll').hover();await page.mouse.wheel(450,0);await page.waitForTimeout(250);check('horizontal scroll does not open detail',await page.locator('[role="dialog"]').count()===0);
  await page.locator('.bottomnav a[href="#overview"]').click();await page.locator('[data-action="tab"][data-value="intraday"]').click();
  await page.screenshot({path:'outputs/treasury-mobile-intraday.png'});
  await page.locator('[data-action="chart"][data-value="candle"]').click();await page.locator('#chart svg').focus();await page.keyboard.press('End');
  check('keyboard minute OHLC tooltip',/開 .*高 .*低 /.test(await page.locator('#chart-tip').innerText()));await page.screenshot({path:'outputs/treasury-mobile-minute-k.png'});
  await page.locator('[data-action="tab"][data-value="monthly"]').click();
  check('M1 rendered TWR and excess',await page.locator('#main').innerText().then(t=>t.includes('+15.50%')&&t.includes('+12.00%')&&t.includes('+3.50 pp')));
  await page.screenshot({path:'outputs/treasury-mobile-monthly.png'});
  await page.locator('#privacy').click();let text=await page.locator('#main').innerText();check('privacy hides amounts charts and tooltip',!text.includes('15.50')&&await page.locator('#chart svg').count()===0);
  await page.locator('.bottomnav a[href="#assets"]').click();await page.locator('.asset-fixed .asset-row').first().click();text=await page.locator('[role="dialog"]').innerText();check('privacy extends to asset quantities',!text.includes('1,000')&&!text.includes('160.00')&&text.includes('••••'));await page.keyboard.press('Escape');await page.locator('#privacy').click();
  await page.goto(base+'/comparison/#ledger');await page.locator('[data-action="comparison"]').first().click();text=await page.locator('#main').innerText();check('C1 differences rendered',text.includes('-120')&&text.includes('+152'));await page.screenshot({path:'outputs/treasury-mobile-comparison.png'});
  await page.setViewportSize({width:1440,height:900});await page.goto(base+'/portfolio/#assets');await page.locator('.asset-fixed .asset-row').first().click();check('desktop right detail',await page.locator('.detail-overlay.docked').count()===1);await page.screenshot({path:'outputs/treasury-desktop-assets-detail.png'});
  await page.goto(base+'/portfolio/');await page.locator('[data-action="tab"][data-value="intraday"]').click();await page.locator('[data-action="chart"][data-value="line"]').click();await page.screenshot({path:'outputs/treasury-desktop-intraday.png'});
  await page.locator('[data-action="chart"][data-value="candle"]').click();await page.locator('#chart svg').focus();await page.keyboard.press('End');await page.screenshot({path:'outputs/treasury-desktop-minute-k.png'});
  await page.locator('[data-action="tab"][data-value="monthly"]').click();await page.screenshot({path:'outputs/treasury-desktop-monthly.png'});
  await page.locator('[data-action="monthly-chart"][data-value="line"]').click();check('monthly cumulative chart switch',await page.locator('#chart svg path.chart-line').count()>=0&&await page.locator('[data-action="monthly-chart"][data-value="line"]').getAttribute('aria-pressed')==='true');
  await page.setViewportSize({width:390,height:844});await page.goto(base+'/portfolio/#assets');await page.evaluate(()=>document.documentElement.style.fontSize='200%');check('large text no document overflow',await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));await page.evaluate(()=>document.documentElement.style.fontSize='');
  let remote=[];const listener=r=>{if(!r.url().startsWith(base)&&!r.url().startsWith('data:'))remote.push(r.url());};page.on('request',listener);await page.goto(base+'/portfolio/');await page.waitForTimeout(1000);page.off('request',listener);check('synthetic static report no external requests',remote.length===0,remote);
  await page.goto(base+'/edge/#assets');await page.locator('#search').fill('海灣');await page.locator('.asset-fixed .asset-row').click();let edgeText=await page.locator('[role="dialog"]').innerText();check('fund NAV and missing FX remain explicit',edgeText.includes('12.50')&&edgeText.includes('USD')&&edgeText.includes('待補'));await page.keyboard.press('Escape');await page.locator('#search').fill('雲岫');await page.locator('.asset-fixed .asset-row').click();check('restricted asset details',await page.locator('[role="dialog"]').innerText().then(t=>t.includes('800.00')&&t.includes('合成限制')));await page.keyboard.press('Escape');
  await page.goto(base+'/comparison/#assets');check('single holding case',await page.locator('.asset-fixed .asset-row').count()===1);
  await page.addInitScript(()=>{window.EventSource=class {constructor(){window.__stream=this;}close(){} send(data){this.onmessage?.({data:JSON.stringify(data)});}};});
  const live={schema_version:4,scope:'all',revision:100000,as_of:'2025-01-31T13:29:00+08:00',market_as_of:'2025-01-31T13:29:00+08:00',market_connected:false,fills_connected:false,stock_value:'222222',total_value:'333333',daily_pnl:'11111',daily_return:'0.01',forming:[],reasons:['synthetic disconnect']};
  await page.route('**/v1/live',route=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(live)}));
  await page.route('**/portfolio/',async route=>{const response=await route.fetch();await route.fulfill({response,body:(await response.text()).replace('"live_api":false','"live_api":true')});});
  await page.goto(base+'/portfolio/');await page.waitForFunction(()=>!!window.__stream);await page.locator('[data-action="tab"][data-value="intraday"]').click();check('live snapshot reconstruction',await page.locator('.hero-number').innerText().then(t=>t.includes('11,111')));
  await page.evaluate(l=>window.__stream.send({...l,revision:99999,daily_pnl:'99999'}),live);check('older push rejected',!(await page.locator('.hero-number').innerText()).includes('99,999'));
  await page.evaluate(l=>window.__stream.send({...l,scope:'OTHER_OWNER',revision:100002,daily_pnl:'88888'}),live);check('foreign scope push rejected',!(await page.locator('.hero-number').innerText()).includes('88,888'));
  await page.locator('#privacy').click();await page.evaluate(l=>window.__stream.send({...l,revision:100001,daily_pnl:'22222'}),live);check('live privacy survives update',!(await page.locator('#main').innerText()).includes('22,222')&&await page.locator('#chart svg').count()===0);
  await page.evaluate(()=>window.__stream.onerror());check('disconnect retains explicit paused state',await page.locator('#mode-label').innerText()==='連線中斷 · 保留最後資料');
  await page.unrouteAll();
  check('browser JavaScript errors',errors.length===0,errors);
  return {synthetic_only:true,tests:results.length,passed:results.filter(r=>r.status==='PASS').length,failed:results.filter(r=>r.status==='FAIL'),results};
}
