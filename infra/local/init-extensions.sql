-- 本地开发的 Postgres 扩展。生产在 Bicep 里通过
-- azure.extensions 服务器参数允许后，由 Alembic 迁移 CREATE EXTENSION。
CREATE EXTENSION IF NOT EXISTS vector;        -- pgvector，§5.6
CREATE EXTENSION IF NOT EXISTS cube;          -- earthdistance 的依赖
CREATE EXTENSION IF NOT EXISTS earthdistance; -- suburb 距离，§5.6 陷阱 2
