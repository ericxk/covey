-- 数据约定 v103（话题索引）：
--   1. 新建 topic_catalog 表：Covey 推来的每个话题一行（号、标题、专项、要点、最后活动时间、群），近期和更早的都有，
--      网页的全部话题列表按最后活动分页、按专项筛，搜索老话题按号、标题、要点找；
--   2. 三个索引：按最后活动倒序、按专项再按最后活动倒序、按话题号；
--   3. 开启 RLS：service_role 全权，使用者本人（authenticated）只读（同 topics）。
-- 只加表，不动已有的表和数据。表没建时网页照旧能用：Covey 推的索引行跳过、搜索退回读历史话题目录。
-- 兼容 PostgreSQL 17.5（妙搭线上库）与 PGlite 18.7（自托管），所有语句可重复执行。
-- 已有的妙搭部署：运行 web/deploy/miaoda/deploy.py --yes 会自动按顺序执行 migrations/ 并替换 <OWNER_UID> 后发布到 online。
-- 撤回：
--   DROP TABLE IF EXISTS topic_catalog;
-- 自托管不用手工跑这段：服务启动时按 server/selfhost/schema.ts 自动补齐。
BEGIN;
CREATE TABLE IF NOT EXISTS topic_catalog (
  key varchar(128) PRIMARY KEY,
  number integer,
  title text NOT NULL DEFAULT '',
  project_key varchar(128),
  essence text NOT NULL DEFAULT '',
  at double precision NOT NULL DEFAULT 0,
  chat text NOT NULL DEFAULT '',
  rev varchar(64) NOT NULL DEFAULT '',
  ver bigint NOT NULL DEFAULT 0,
  data jsonb NOT NULL DEFAULT '{}'::jsonb,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END)
);
COMMENT ON TABLE topic_catalog IS 'Covey 推来的话题索引（数据约定 v103）：每个话题一行，近期和更早的都有，网页的全部话题列表和搜索老话题用';
CREATE INDEX IF NOT EXISTS idx_topic_catalog_at ON topic_catalog(at DESC, key DESC);
CREATE INDEX IF NOT EXISTS idx_topic_catalog_project ON topic_catalog(project_key, at DESC, key DESC);
CREATE INDEX IF NOT EXISTS idx_topic_catalog_number ON topic_catalog(number);
ALTER TABLE topic_catalog ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS service_role_bypass_policy ON topic_catalog;
CREATE POLICY service_role_bypass_policy ON topic_catalog TO service_role USING (true);
DROP POLICY IF EXISTS "只有主人能看" ON topic_catalog;
CREATE POLICY "只有主人能看" ON topic_catalog AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
COMMIT;
