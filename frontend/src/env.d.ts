/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** 可选：覆盖 API 基础路径（默认同源 /api）。 */
  readonly VITE_API_BASE_URL?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
