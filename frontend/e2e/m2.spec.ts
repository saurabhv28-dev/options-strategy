import {test,expect} from '@playwright/test';
test('M2 real deployment, callback route and historical preservation',async({page,request})=>{
 await page.goto('http://localhost:5173/settings');
 await expect(page.getByRole('heading',{name:'Kite connection'})).toBeVisible();
 await expect(page.getByRole('link',{name:'Connect Kite'})).toHaveAttribute('href','http://127.0.0.1:8765/api/v1/kite/auth/start');
 await page.screenshot({path:'../reports/m2/settings.png',fullPage:true});
 const start=await request.get('http://127.0.0.1:8765/api/v1/kite/auth/start',{maxRedirects:0});
 expect(start.status()).toBe(303);
 // Do not print, persist or attach the broker URL (contains the private API key).
 expect(new URL(start.headers()['location']).hostname).toBe('kite.zerodha.com');
 const status=await request.get('http://127.0.0.1:8000/api/v1/kite/status');
 expect((await status.json()).configured).toBe(true);
 await page.goto('/');await expect(page.getByText('1,231',{exact:true})).toBeVisible();
 await expect(page.locator('.market-tile')).toHaveCount(2);
 await page.screenshot({path:'../reports/m2/dashboard.png',fullPage:true});
 await page.goto('/options');await expect(page.getByRole('heading',{name:/Option chain ·/})).toBeVisible();
 await page.screenshot({path:'../reports/m2/option-chain.png',fullPage:true});
 await page.goto('/health');await expect(page.getByRole('heading',{name:'Live data health'})).toBeVisible();
 await page.screenshot({path:'../reports/m2/health.png',fullPage:true});
});
test('TEST_FIXTURE / SIMULATED push ordering and browser update latency',async({page})=>{
 const sample={schema_version:'1.0',epoch:'TEST_FIXTURE',sequence:1,server_time:new Date().toISOString(),status:{stream_status:'SIMULATED'},indices:['NIFTY','BANKNIFTY'].map(index=>({index,source:'TEST_FIXTURE',data_status:'SIMULATED',spot:100,spot_change_pct:null,selected_expiry:'2026-11-26',trading_dte:2,exchange_ts:null,atm_call:null,atm_put:null}))};
 await page.route('**/api/v1/market/snapshot',r=>r.fulfill({json:sample}));
 let push:((data:string)=>void)|undefined;
 await page.routeWebSocket('**/ws/v1/market',ws=>{push=data=>ws.send(data);ws.send(JSON.stringify(sample))});
 await page.goto('/');await expect(page.locator('.market-tile').first()).toContainText('100');
 const start=Date.now();push!(JSON.stringify({...sample,sequence:2,indices:sample.indices.map(s=>({...s,spot:123.456}))}));
 await expect(page.locator('.market-tile').first()).toContainText('123.456');
 const elapsed=Date.now()-start;expect(elapsed).toBeLessThan(2000);
 push!(JSON.stringify({...sample,sequence:1}));await expect(page.locator('.market-tile').first()).toContainText('123.456');
 console.log(`TEST_FIXTURE / SIMULATED browser push-to-render: ${elapsed}ms (not real broker latency)`);
});
