import { expect, test } from '@playwright/test'

// a student who started in Fall 2024, pasting their history from Student Center; each
// plan has a term the solver can make lighter
const STUDENTS = [
  {
    college: 'Engineering (B.S.)',
    history: [
      'FA24 CS 1110, MATH 1910, CHEM 2090, ENGL 1105',
      'SP25 CS 2110, MATH 1920, PHYS 1112, PHYS 1110, ENGL 1111, ENGRI 1101',
      'FA25 CS 2800, MATH 2940, PHYS 2213, ECON 1110',
      'SP26 CS 3110, ENGRD 2700, PHYS 2214, PSYCH 1101, PHIL 1100',
      'FA26 CS 3780, CS 4820, ORIE 3300, GOVT 1111',
    ],
  },
  {
    college: 'Arts & Sciences (B.A.)',
    history: [
      'FA24 CS 1110, MATH 1110, ENGL 1105, ECON 1110',
      'SP25 CS 2110, MATH 1120, ENGL 1111, PHIL 1100',
      'FA25 CS 2800, MATH 2210, SPAN 2090, ARTH 1100',
      'SP26 CS 3110, CS 3780, CHEM 2070, BIOEE 1610',
      'FA26 CS 4820, CS 4320, GOVT 1503, PMA 2300',
    ],
  },
]

for (const student of STUDENTS) {
  test(`${student.college}: onboard, ask the advisor, apply and undo`, async ({ page }) => {
    await page.goto('/login')
    await page.getByLabel(/code/i).fill(`E2E-${Date.now()}`)
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(/\/onboarding/)

    // the radio itself is visually hidden; its card is what a student clicks
    const program = page.getByRole('radio', { name: student.college })
    await page.locator('label', { has: program }).click()
    await expect(program).toBeChecked()
    await page.getByRole('textbox', { name: /paste your courses/ }).fill(student.history.join('\n'))
    await page.getByRole('button', { name: 'Read my courses' }).click()
    await page.getByRole('button', { name: 'Looks right. Continue' }).click()
    await page.getByRole('button', { name: 'Skip questions' }).click()

    await expect(page).toHaveURL(/\/plan/, { timeout: 60_000 })
    await expect(page.getByRole('heading', { name: 'Your degree plan' })).toBeVisible()
    const graph = page.getByRole('region', { name: 'Degree graph' })
    await expect(graph.getByRole('button', { name: /^CS 3110,/ })).toBeVisible()

    const box = page.getByPlaceholder('Message the advisor')
    await box.fill('Can you make my heaviest semester lighter?')
    await box.press('Enter')
    await expect(page.getByRole('heading', { name: 'Previewing the advisor’s proposal' })).toBeVisible({
      timeout: 60_000,
    })
    await page.getByRole('button', { name: 'Apply' }).click()
    await expect(page.getByText('Applied.')).toBeVisible()
    await page.getByRole('button', { name: 'Undo' }).click()
    await expect(page.getByRole('heading', { name: 'Your degree plan' })).toBeVisible()
  })
}
