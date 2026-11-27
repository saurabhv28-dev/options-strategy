import { test, expect } from '@playwright/test';
test('real archive, filtering, unavailable bank and lineage',async({page})=>{
 await page.goto('/');
 await expect(page.getByRole('heading',{name:'Historical benchmarks',exact:true})).toBeVisible();
 await expect(page.getByText('1,231',{exact:true})).toBeVisible();
 await expect(page.locator('tbody tr')).toHaveCount(5);
 await page.screenshot({path:'../docs/evidence/dashboard-desktop.png',fullPage:true});
 await page.getByLabel('History window').selectOption('4W');
 await expect(page.locator('tbody')).toContainText('VERY_LOW_SAMPLE');
 await page.getByLabel('Trading DTE').selectOption('3');
 await expect(page.locator('tbody tr')).toHaveCount(1);
 await page.getByRole('combobox',{name:'Index',exact:true}).selectOption('BANKNIFTY');
 await expect(page.getByRole('heading',{name:'History unavailable'})).toBeVisible();
 await expect(page.locator('.market-tile')).toHaveCount(2);
 await page.getByRole('link',{name:'Data Health',exact:false}).first().click();
 await page.getByRole('button',{name:/dte_benchmarks.csv/}).click();
 await expect(page.getByRole('dialog')).toContainText('sha256');
 await page.getByRole('button',{name:'Close source'}).click();
 await page.screenshot({path:'../docs/evidence/data-health.png',fullPage:true});
});
test('mobile layout and future feature shell',async({page})=>{
 await page.setViewportSize({width:390,height:844});
 await page.goto('/benchmarks');
 await expect(page.locator('tbody tr')).toHaveCount(5);
 expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
 await page.screenshot({path:'../docs/evidence/benchmarks-mobile.png',fullPage:true});
 await page.getByRole('link',{name:/Execution/}).click();
 await expect(page.getByText('Execution not enabled.',{exact:true})).toBeVisible();
});
