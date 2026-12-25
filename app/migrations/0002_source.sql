-- 'assistant': an entry proposed over MCP. It has no stored file.
ALTER TABLE documents ADD COLUMN source TEXT NOT NULL DEFAULT 'file';
