async (page) => {
  const results=[],errors=[],external=[];
  const check=(name,pass)=>results.push({name,status:pass?'PASS':'FAIL'});
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',r=>{if(!r.url().startsWith('http://127.0.0.1:59124/')&&!r.url().startsWith('data:'))external.push(r.url());});
  await page.goto('http://127.0.0.1:59124/#personal-finance');
  await page.reload();
  if(!await page.evaluate(()=>JSON.parse(document.querySelector('#report-data').textContent).synthetic))throw Error('Synthetic report required');
  await page.getByRole('button',{name:'還款時間軸',exact:true}).click();
  let content=await page.locator('#main').innerText();
  check('verified and estimated debt separate',content.includes('最後已核本金')&&content.includes('現況估計本金')&&content.includes('100,000')&&content.includes('105,000')&&content.includes('不可相加'));
  check('broker ratio and quote ratio separate',content.includes('203.50%')&&content.includes('214.29%')&&content.includes('01/09 13:00:00')&&content.includes('01/11 13:30:00'));
  await page.getByText('核准、換約與清償時間軸',{exact:true}).first().click();
  check('original maturity distinct from settlement',await page.locator('#main').innerText().then(t=>t.includes('原合約到期（不代表結清）')&&t.includes('核准紀錄（非撥款證據）')));
  await page.getByLabel('到期處理情境').first().selectOption('rollover');
  check('rollover remains unconfirmed',await page.locator('#main').innerText().then(t=>t.includes('不假設續借成功')&&t.includes('待確認')));
  for(const width of [320,390,1440]){
    await page.setViewportSize({width,height:width===1440?1100:844});
    for(const tab of ['還款時間軸','私人應收款','薪資','員工持股']){
      await page.getByRole('button',{name:tab,exact:true}).click();
      check('no overflow '+width+' '+tab,await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    }
  }
  await page.getByRole('button',{name:'私人應收款',exact:true}).click();
  content=await page.locator('#main').innerText();
  check('verified claim and candidate separate',content.includes('14,500')&&content.includes('11,600')&&content.includes('待核，不列入資產'));
  await page.getByRole('button',{name:'薪資',exact:true}).click();
  check('net salary no invented gross',await page.locator('#main').innerText().then(t=>t.includes('已核淨薪、應發待補')&&t.includes('23,000')&&t.includes('待確認')));
  await page.getByRole('button',{name:'還款時間軸',exact:true}).click();
  await page.locator('#privacy').click();
  content=await page.locator('#main').innerText();
  check('private debt amounts ratios quantities identifiers hidden',!['100,000','105,000','203.50','214.29','5,000','待補收付證據','demo-pending-old'].some(x=>content.includes(x))&&content.includes('••••'));
  check('private charts absent',await page.locator('.fin-chart svg').count()===0);
  await page.getByRole('button',{name:'私人應收款',exact:true}).click();
  content=await page.locator('#main').innerText();
  check('private receivables hidden',!['友人甲','14,500','11,600','25,000'].some(x=>content.includes(x)));
  await page.locator('#privacy').click();
  await page.getByRole('button',{name:'還款時間軸',exact:true}).click();
  await page.getByLabel('到期處理情境').first().selectOption('repay');
  await page.screenshot({path:'output/playwright/fin02-desktop.png'});
  await page.setViewportSize({width:390,height:844});
  await page.locator('article.panel').filter({has:page.getByRole('heading',{name:'待補收付證據',exact:true})}).scrollIntoViewIfNeeded();
  await page.screenshot({path:'output/playwright/fin02-mobile.png'});
  await page.getByRole('button',{name:'私人應收款',exact:true}).click();
  await page.screenshot({path:'output/playwright/fin02-receivables-mobile.png'});
  check('browser errors absent',errors.length===0);
  check('no external network',external.length===0);
  return {synthetic_only:true,tests:results.length,passed:results.filter(x=>x.status==='PASS').length,failed:results.filter(x=>x.status==='FAIL'),errors,results};
}
