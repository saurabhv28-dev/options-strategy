import {test,expect} from '@playwright/test';
// Opt-in REAL deployment acceptance for M4. No fixtures, no mocks. Set VERIFY_M4_LIVE=1.
test('REAL deployment: Market Regimes shows persisted assessments, verified history and validation',async({page,request})=>{
 test.skip(process.env.VERIFY_M4_LIVE!=='1','Opt-in real deployment acceptance');
 const over=await (await request.get('/api/v1/regimes/overview?index=NIFTY')).json();
 expect(over.history.status).toBe('VERIFIED');
 expect(over.horizons.map((h:any)=>h.horizon)).toEqual(['INTRADAY_2_4H','NEXT_SESSION','MULTI_SESSION_3_5']);
 const perf=await (await request.get('/api/v1/regimes/performance?index=NIFTY')).json();
 expect(perf.status).toBe('READY');
 expect(perf.parameters.fitted_parameters).toBe('NONE');
 await page.goto('/regimes?index=NIFTY');
 await expect(page.getByRole('heading',{name:'Market Regimes',level:1})).toBeVisible();
 await expect(page.locator('article.horizon-card')).toHaveCount(3);
 await expect(page.getByRole('region',{name:'Regime data reliability'})).toContainText('SHA-256 checked');
 await expect(page.getByRole('region',{name:'Historical performance'})).toContainText('fitted parameters: NONE');
 await page.screenshot({path:'../reports/m4/live-dashboard.png',fullPage:true});
 await page.goto('/regimes?index=BANKNIFTY');
 await expect(page.locator('article.horizon-card')).toHaveCount(3);
 await page.screenshot({path:'../reports/m4/live-dashboard-banknifty.png',fullPage:true});
 await page.setViewportSize({width:390,height:844});
 await page.goto('/regimes?index=NIFTY');
 await expect(page.locator('article.horizon-card')).toHaveCount(3);
 expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
 await page.screenshot({path:'../reports/m4/live-dashboard-mobile.png',fullPage:true});
});
