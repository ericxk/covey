-- 数据约定 v110（插件面板槽）：
--   1. 新建 panel_events 表：Covey 推来的插件面板事件，每个话题的每个面板一行一条（主键 话题、插件、面板、seq），
--      服务端只留每个面板最近 200 条、7 天内的；面板的快照和长轮询读它，不进 /api/snapshot；
--   2. 新建 panel_bundles 表：每个面板当前版本装配好的单包 HTML（主键 插件、面板），页面按 sha256 取；
--   3. 一个按时刻的索引（清 7 天前的事件用）；
--   4. 开启 RLS：service_role 全权，使用者本人（authenticated）只读（同 topics）。
-- 只加表，不动已有的表和数据。表没建时网页照旧能用：Covey 推的面板条目跳过（服务端回 panel_events_missing），面板接口回 404。
-- 兼容 PostgreSQL 17.5（妙搭线上库）与 PGlite 18.7（自托管），所有语句可重复执行。
-- 已有的妙搭部署：运行 web/deploy/miaoda/deploy.py --yes 会自动按顺序执行 migrations/ 并替换 <OWNER_UID> 后发布到 online。
-- 撤回：
--   DROP TABLE IF EXISTS panel_events;
--   DROP TABLE IF EXISTS panel_bundles;
-- 自托管不用手工跑这段：服务启动时按 server/selfhost/schema.ts 自动补齐。
BEGIN;
CREATE TABLE IF NOT EXISTS panel_events (
  topic_key varchar(128) NOT NULL,
  plugin_id varchar(32) NOT NULL,
  panel_id varchar(32) NOT NULL,
  seq bigint NOT NULL,
  ts bigint NOT NULL DEFAULT 0,
  turn_key varchar(128) NOT NULL DEFAULT '',
  kind varchar(16) NOT NULL DEFAULT '',
  data jsonb NOT NULL DEFAULT '{}'::jsonb,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  PRIMARY KEY (topic_key, plugin_id, panel_id, seq)
);
COMMENT ON TABLE panel_events IS 'Covey 推来的插件面板事件（数据约定 v110）：每个话题的每个面板留最近 200 条、7 天，面板的快照和长轮询用，不进 /api/snapshot';
CREATE INDEX IF NOT EXISTS idx_panel_events_ts ON panel_events(ts);

CREATE TABLE IF NOT EXISTS panel_bundles (
  plugin_id varchar(32) NOT NULL,
  panel_id varchar(32) NOT NULL,
  sha256 varchar(64) NOT NULL DEFAULT '',
  bytes integer NOT NULL DEFAULT 0,
  version varchar(64) NOT NULL DEFAULT '',
  html text NOT NULL DEFAULT '',
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  PRIMARY KEY (plugin_id, panel_id)
);
COMMENT ON TABLE panel_bundles IS 'Covey 推来的插件面板单包（数据约定 v110）：每个面板只留当前版本装配好的一份 HTML，按 sha256 给页面';
ALTER TABLE panel_events ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS service_role_bypass_policy ON panel_events;
CREATE POLICY service_role_bypass_policy ON panel_events TO service_role USING (true);
DROP POLICY IF EXISTS "只有主人能看" ON panel_events;
CREATE POLICY "只有主人能看" ON panel_events AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
ALTER TABLE panel_bundles ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS service_role_bypass_policy ON panel_bundles;
CREATE POLICY service_role_bypass_policy ON panel_bundles TO service_role USING (true);
DROP POLICY IF EXISTS "只有主人能看" ON panel_bundles;
CREATE POLICY "只有主人能看" ON panel_bundles AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
COMMIT;
