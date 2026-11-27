import {test,expect} from '@playwright/test';
// Opt-in REAL broker acceptance: requires an authenticated feed during market hours. No fixtures, no mocks.
test('REAL feed: M3 dashboard shows live premiums, matched history and advancing minute recorder',async({page,request})=>{
 test.skip(process.env.VERIFY_KITE_LIVE!=='1','Opt-in real broker acceptance; requires active authenticated feed');
 const first=await (await request.get('/api/v1/premiums/overview?index=NIFTY')).json();
 expect(first.feed.spot_status).toBe('LIVE');
 await page.goto('/premiums?index=NIFTY');
 await expect(page.getByRole('region',{name:'Market data freshness'})).toContainText('LIVE');
 await expect(page.getByText('Reconciled 180/180 keys')).toBeVisible();
 const comparable=first.expiries.find((e:any)=>e.comparability==='COMPARABLE');
 if(comparable){
  await expect(page.getByRole('tab',{selected:true})).toContainText(comparable.expiry);
  await expect(page.getByText('INDICATIVE · INTRADAY vs EOD')).toBeVisible();
  await expect(page.locator('tbody tr',{has:page.locator('th',{hasText:/^5Y$/})})).toContainText(/\d+\.\d/);
 }
 for(const e of first.expiries.filter((e:any)=>e.trading_dte===0)){
  await expect(page.getByRole('tab',{name:new RegExp(e.expiry)})).toContainText('ZERO DTE NO BENCHMARK');
 }
 await expect(page.getByRole('region',{name:'Rolling ATM',exact:true})).toContainText('LIVE');
 await page.screenshot({path:'../reports/m3/live-dashboard.png',fullPage:true});
 await expect.poll(async()=>(await (await request.get('/api/v1/premiums/overview?index=NIFTY')).json()).recorder.last_recorded_minute,{timeout:75000,intervals:[5000]}).not.toBe(first.recorder.last_recorded_minute);
 await page.goto('/premiums?index=BANKNIFTY');
 await expect(page.getByText('NO VALIDATED HISTORY').first()).toBeVisible();
 await expect(page.getByRole('region',{name:'Rolling ATM',exact:true})).toContainText('Strike');
 await page.screenshot({path:'../reports/m3/live-dashboard-banknifty.png',fullPage:true});
 await page.setViewportSize({width:390,height:844});
 await page.goto('/premiums?index=NIFTY');
 await expect(page.getByRole('tab').first()).toBeVisible();
 expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
 await page.screenshot({path:'../reports/m3/live-dashboard-mobile.png',fullPage:true});
});
