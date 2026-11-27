import {test,expect} from '@playwright/test';
test('TEST_FIXTURE stale cached prices are clearly marked and retry preserves login',async({page})=>{
 const data={schema_version:'1.0',epoch:'TEST_FIXTURE',sequence:1,server_time:'2026-11-23T05:00:30Z',status:{stream_status:'SIMULATED'},indices:['NIFTY','BANKNIFTY'].map(index=>({index,source:'TEST_FIXTURE',data_status:'SIMULATED',spot:100,spot_change_pct:null,selected_expiry:'2026-11-23',trading_dte:0,exchange_ts:'2026-11-23T05:00:00Z',received_at:'2026-11-23T05:00:00Z',atm_call:null,atm_put:null}))};
 await page.route('**/api/v1/market/snapshot',r=>r.fulfill({json:data}));
 await page.route('**/api/v1/kite/status',r=>r.fulfill({json:{configured:true,authenticated:true,session_status:'AUTHENTICATED',stream_status:'DISCONNECTED',is_market_open:true}}));
 let retried=false;
 await page.route('**/api/v1/kite/reconnect',r=>{retried=true;expect(r.request().method()).toBe('POST');expect(r.request().headers()['x-research-action']).toBe('1');return r.fulfill({json:{authenticated:true,stream_status:'CONNECTING'}})});
 await page.routeWebSocket('**/ws/v1/market',ws=>ws.send(JSON.stringify(data)));
 await page.goto('/settings');
 await expect(page.locator('.market-tile').first()).toContainText('Last received price');
 await expect(page.locator('.market-tile').first()).toContainText('not live');
 await expect(page.locator('.market-tile').first()).toContainText('30s ago');
 await expect(page.locator('.market-tile').first()).toContainText('IST');
 await page.getByRole('button',{name:'Retry live feed'}).click();expect(retried).toBeTruthy();
 await expect(page.getByRole('button',{name:'Disconnect Kite'})).toBeVisible();
});
