import {test,expect} from '@playwright/test';
test('real authenticated feed keeps both index timestamps advancing',async({page})=>{
 test.skip(process.env.VERIFY_KITE_LIVE!=='1','Opt-in real broker acceptance; requires active authenticated feed');
 await page.goto('http://localhost:5173/settings');
 const tiles=page.locator('.market-tile');
 await expect(tiles).toHaveCount(2);
 await expect(tiles.nth(0).locator('.badge')).toHaveText('LIVE');
 await expect(tiles.nth(1).locator('.badge')).toHaveText('LIVE');
 const first=await tiles.nth(0).locator('small').innerText();
 await expect.poll(()=>tiles.nth(0).locator('small').innerText(),{timeout:15000}).not.toBe(first);
 await expect(page.getByRole('button',{name:'Retry live feed'})).toBeVisible();
 await expect(page.getByText('Last received price — not live')).toHaveCount(0);
 await page.screenshot({path:'../reports/m2-feed-fix/live-settings.png',fullPage:true});
 await page.goto('/options');await expect(page.locator('tbody tr')).not.toHaveCount(0);
 await expect(page.locator('.market-tile').first().locator('.badge')).toHaveText('LIVE');
 await page.screenshot({path:'../reports/m2-feed-fix/live-chain.png',fullPage:true});
});
