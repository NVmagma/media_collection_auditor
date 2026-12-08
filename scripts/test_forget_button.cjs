/* Drive the Forget button against a fake endpoint. No request reaches an auditor. */
const assert=require('node:assert/strict');const fs=require('fs');
const {chromium}=require('../tests/dashboard-browser/node_modules/playwright');
(async()=>{const browser=await chromium.launch();try{
  const page=await browser.newPage();const posts=[],dialogs=[],errors=[];
  let loads=0,accept=false,reply='ok';
  page.on('pageerror',error=>errors.push(error.message));
  page.on('dialog',dialog=>{dialogs.push([dialog.type(),dialog.message()]);return accept?dialog.accept():dialog.dismiss();});
  await page.route('**/*',route=>{
    const request=route.request(),url=new URL(request.url());
    if(url.pathname==='/review'){loads+=1;return route.fulfill({contentType:'text/html',body:fs.readFileSync(process.argv[2])});}
    if(url.pathname==='/api/forget-missing'){
      posts.push(request.postDataJSON());
      if(reply==='offline')return route.abort();
      return route.fulfill({status:reply==='ok'?200:409,contentType:'application/json',
        body:JSON.stringify(reply==='ok'?{ok:true}:{ok:false,message:'A folder with that name exists, so the record was kept.'})});
    }
    return route.fulfill({status:404,body:''});
  });
  await page.goto('http://fixture.invalid/review');
  const button=page.locator('button.forget-missing').first();
  const click=async()=>{const seen=dialogs.length;await button.click();return seen;};
  const alerted=async text=>{
    await page.waitForFunction(()=>!document.querySelector('button.forget-missing').disabled);
    assert.equal(dialogs.at(-1)[0],'alert');assert.match(dialogs.at(-1)[1],text);
  };

  await click();
  assert.equal(dialogs.at(-1)[0],'confirm');assert.deepEqual(posts,[],'cancel must not send');

  accept=true;reply='refused';
  await Promise.all([page.waitForEvent('dialog',d=>d.type()==='alert'),click()]);
  await alerted(/record was kept/);
  assert.deepEqual(Object.keys(posts[0]).sort(),['csrf','library','stage','title']);
  assert.ok(Object.values(posts[0]).every(Boolean));

  reply='offline';
  await Promise.all([page.waitForEvent('dialog',d=>d.type()==='alert'),click()]);
  await alerted(/could not be sent/);

  reply='ok';assert.equal(loads,1);
  await Promise.all([page.waitForEvent('load'),click()]);
  assert.equal(loads,2,'success reloads the page');assert.equal(posts.length,3);
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({forget_button_browser_verified:true,production_changes_performed:false}));
}finally{await browser.close();}})().catch(error=>{console.error(error);process.exitCode=1;});
