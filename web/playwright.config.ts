import { defineConfig } from '@playwright/test'

// One smoke test per screen, against the sample data (VITE_MOCK=1), so it needs no API.
// The full flow against the real API is playwright.e2e.config.ts.
export default defineConfig({
  testDir: 'e2e/smoke',
  timeout: 30_000,
  retries: process.env.CI ? 1 : 0,
  use: { baseURL: 'http://localhost:5174', viewport: { width: 1440, height: 900 } },
  webServer: {
    command: 'npx vite --port 5174 --strictPort',
    env: { VITE_MOCK: '1' },
    url: 'http://localhost:5174/login',
    reuseExistingServer: !process.env.CI,
  },
})
