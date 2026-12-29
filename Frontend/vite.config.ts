import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig(({ command, mode }) => {
  if (command === 'build') {
    const api = loadEnv(mode, process.cwd(), 'VITE_').VITE_API_BASE_URL
    if (!api?.trim()) throw new Error('Set VITE_API_BASE_URL before building the frontend.')
  }
  return { plugins: [react()] }
})
