import { expect, test } from '@playwright/test'

test.beforeEach(async ({ page }) => {
  await page.goto('/login')
  await page.getByLabel(/code/i).fill('TEST-1')
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/\/plan/)
})

test('plan: the degree graph, its requirements and the semesters view', async ({ page }) => {
  await expect(page.getByRole('heading', { name: 'Your degree plan' })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Requirements' })).toBeVisible()
  const graph = page.getByRole('region', { name: 'Degree graph' })
  await expect(graph.getByRole('button', { name: /^CS 1110,/ })).toBeVisible()
  await page.getByRole('button', { name: 'semesters' }).click()
  await expect(page.getByRole('button', { name: 'semesters' })).toHaveAttribute('aria-pressed', 'true')
})

test('advisor: a proposal opens in the graph and can be applied and undone', async ({ page }) => {
  const box = page.getByPlaceholder('Message the advisor')
  await box.fill('Can you make spring lighter?')
  await box.press('Enter')
  await expect(page.getByRole('heading', { name: 'Previewing the advisor’s proposal' })).toBeVisible()
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByText('Applied.')).toBeVisible()
  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(page.getByRole('heading', { name: 'Your degree plan' })).toBeVisible()
})

test('explore: open slots by term, and the options for one', async ({ page }) => {
  await page.getByRole('link', { name: 'Explore' }).click()
  await expect(page.getByRole('heading', { name: 'Explore open slots' })).toBeVisible()
  await page.getByRole('link', { name: /Liberal studies/ }).first().click()
  await expect(page).toHaveURL(/\/explore\/ls/)
})

test('profile: facts, the memory switch and the conflict card', async ({ page }) => {
  await page.goto('/profile')
  await expect(page.getByRole('heading', { name: 'What the advisor knows about you' })).toBeVisible()
  const memory = page.getByRole('switch', { name: /Remember between sessions/ })
  await expect(memory).toBeChecked()
  await expect(page.getByRole('region', { name: 'Conflicting information' })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Goals and preferences' })).toBeVisible()
})

test('onboarding: program, terms and the ways to bring in courses', async ({ page }) => {
  await page.goto('/onboarding')
  await expect(page.getByRole('radio', { name: 'Engineering (B.S.)' })).toBeVisible()
  await expect(page.getByRole('radio', { name: 'Arts & Sciences (B.A.)' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Choose PDF' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Read my courses' })).toBeDisabled()
  await page.getByRole('textbox', { name: /paste your courses/ }).fill('FA24 CS 1110')
  await expect(page.getByRole('button', { name: 'Read my courses' })).toBeEnabled()
})
