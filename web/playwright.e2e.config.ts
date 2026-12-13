import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { defineConfig } from '@playwright/test'

// The whole student flow against the real API, with the scripted advisor standing in for
// the model (no key, same answer every run) and a scratch database.
const db = join(tmpdir(), `coursecompass-e2e-${process.pid}.db`)
const api = `ADVISOR_PROVIDER=scripted DATABASE_URL=sqlite:///${db}`

export default defineConfig({
  testDir: 'e2e/flow',
  timeout: 120_000,
  workers: 1,
  use: { baseURL: 'http://localhost:5175', viewport: { width: 1440, height: 900 } },
  webServer: [
    {
      command: `cd ../backend && rm -f ${db} && ${api} uv run alembic upgrade head && ${api} uv run uvicorn app.main:app --port 8001`,
      url: 'http://localhost:8001/api/health',
      timeout: 120_000,
      reuseExistingServer: false,
    },
    {
      command: 'npx vite --port 5175 --strictPort',
      env: { API_URL: 'http://localhost:8001', VITE_MOCK: '0' },
      url: 'http://localhost:5175/login',
      reuseExistingServer: false,
    },
  ],
})
