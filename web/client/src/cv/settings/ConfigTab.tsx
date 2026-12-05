/** 设置页「模型」页签（从 Settings.tsx 搬出来，T1171）：一张卡片一行一个角色；后面是旧版 Covey（v21 及以前）推的管家页 MainTab。 */
import React from 'react';
import type { SettingsConfigPage, SettingsExtensionRow, SettingsExtensionSection, SettingsMainPage, SettingsProxyPage, SettingsRow } from '@shared/api.interface';
import { useTick } from '../ui';
import { Note, Receipt, type Ops } from '../settingsOps';
import { recentLines, type RecentLine } from '../assistRecent';
import { whenLine } from '../settingsSearch';
import {
  Top,
  Rows,
  role,
  TOPIC_LAYOUT,
  MAIN_LAYOUT,
  LEAD_LAYOUT,
  PROXY_LAYOUT,
  ASSIST_LAYOUT,
  Item,
  LineView,
  TimeRow,
  isModelRow,
  modelRowsOf,
  inPickerOf,
} from './parts';
import { ModelPicker } from './ModelPicker';
import { proxyMk } from './ProxyTab';

/** 记住的工作区：管家问过“以后这类直接开工吗”、用户同意过的，每项可移除 */
const Trusted: React.FC<{ items: { key: string; text: string }[]; ops: Ops }> = ({ items, ops }) => (
  <>
    <h4 className="st-h4">记住的工作区</h4>
    <div className="st-list">
      {items.length ? items.map((t) => (
        <div key={t.key} className="st-r st-tr">
          <div className="st-c">
            <div className="st-ro"><span className="st-val">{t.text}</span>
              <button type="button" className="st-link" disabled={ops.st[`untrust:${t.key}`]?.phase === 'saving'} onClick={() => void ops.run(`untrust:${t.key}`, { what: 'untrust', key: t.key })}>移除</button>
            </div>
            <Receipt s={ops.st[`untrust:${t.key}`]} />
          </div>
        </div>
      )) : <div className="st-r st-tr"><span className="st-faint">还没有记住的工作区</span></div>}
    </div>
  </>
);

/** 辅助模型最近一次（T1001：常开，不再要点一下才展开）：分流、整理专项、记忆自己长各一行，名字、结果（连原因和兜底）、耗时、
 * 时间；用了谁放在悬停提示里。橙字是没成但有兜底（超时按新开处理），红字要处理，灰字没调模型 */
const RecentRuns: React.FC<{ lines: RecentLine[] }> = ({ lines }) =>
  lines.length ? (
    <div className="st-runs" role="table" aria-label="辅助模型最近一次">
      {lines.map((x: RecentLine) => (
        <div key={x.key} className={`st-run ${x.tone}`} role="row" title={x.who !== '—' ? `用了 ${x.who}` : undefined}>
          <span className="st-run-f" role="cell">{x.feature}</span>
          <span className={`st-run-o ${x.tone}`} role="cell">{x.result}</span>
          <span className="st-run-t" role="cell">{x.took}</span>
          <span className="st-run-a" role="cell">{x.when}</span>
        </div>
      ))}
    </div>
  ) : <div className="st-runs"><span className="st-faint">还没调过模型</span></div>;

/** 管家和负责人：T982 起两者用同一套配置，新版 Covey 只推 main 一段；旧版 Covey 还推 lead 时多一行“专项负责人”；
 * 压缩阈值紧跟在它们后面（讲的是管家的会话） */
const RolesItems: React.FC<{ main?: SettingsConfigPage['main']; lead?: SettingsConfigPage['lead']; ops: Ops; next?: Record<string, SettingsRow[]> }> = ({ main, lead, ops, next }) => {
  // 压缩阈值（T1001）收进管家和负责人的弹层，按钮上写“压缩 30 万”；别的不是模型的行（旧版 Covey 推的）照旧单独一行
  const inPicker = (r: SettingsRow): boolean => isModelRow(r) || r.key === 'compact';
  const mainModel: SettingsRow[] = (main?.rows ?? []).filter(inPicker);
  const mainEff: string = whenLine(mainModel);
  const leadEff: string = whenLine(lead?.rows ?? []);
  return (
    <>
      {main && mainModel.length ? (
        <Item label={main.title} hint={main.note}>
          <ModelPicker title={`${main.title}的模型`} rows={mainModel} layout={MAIN_LAYOUT} ops={ops} eff={mainEff} next={next} />
        </Item>
      ) : null}
      {lead && lead.rows.length ? (
        <Item label={lead.title} hint={lead.note}>
          <ModelPicker title={`${lead.title}的模型`} rows={lead.rows} layout={LEAD_LAYOUT} ops={ops} eff={leadEff} />
        </Item>
      ) : null}
      {(main?.rows ?? []).filter((r: SettingsRow) => !inPicker(r)).map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} />)}
    </>
  );
};

/** 扩展设置的一行（v64）：标签在左、控件在右（同上面各行的下拉），文字框失焦或回车时保存、下拉选了就保存；保存中不能再改，
 * 回执在控件下面 */
const ExtensionRow: React.FC<{ section: string; row: SettingsExtensionRow; ops: Ops }> = ({ section, row, ops }) => {
  const id = `extension:${section}:${row.id}`;
  const phase: string | undefined = ops.st[id]?.phase;
  const busy: boolean = phase === 'saving';
  const [text, setText] = React.useState<string>(row.value);
  // 存成以后文字框回到推来的值：Covey 可能改成规范写法（/Agent 存成 /agent），这时 row.value 没变也要回去；没存成时留着写的，好改
  React.useEffect(() => { if (phase === undefined || phase === 'done') setText(row.value); }, [row.value, phase]);
  const save = (value: string): void => {
    if (value !== row.value) void ops.run(id, { what: 'extension', section, row: row.id, value });
  };
  return (
    <div className="st-ext-r" title={row.hint || undefined}>
      <span className="st-ext-l">{row.label}</span>
      <div className="st-selc">
        {row.kind === 'select' ? (
          <select className="st-sel" value={row.value} disabled={busy} aria-label={row.label}
            onChange={(e: React.ChangeEvent<HTMLSelectElement>) => save(e.target.value)}>
            {(row.options ?? []).map((o: { value: string; label: string }) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        ) : (
          <input className="st-in-t" value={text} maxLength={100} disabled={busy} aria-label={row.label}
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setText(e.target.value)}
            onBlur={() => save(text.trim())}
            onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) save(text.trim()); }} />
        )}
        <Receipt s={ops.st[id]} />
      </div>
    </div>
  );
};

/** 扩展自己的一节（v64）：名字在左、各行在右，说明挂在名字的悬停提示上。右边是 .st-ext 两列格子，不套 .st-list：它带
 * container-type:inline-size，放进按内容收缩宽度的 .st-item-c 里量出来宽度是 0，整列只剩两条边框、控件全被裁掉（T1237） */
const ExtensionItem: React.FC<{ s: SettingsExtensionSection; ops: Ops }> = ({ s, ops }) => (
  <Item label={s.title} hint={s.note} top>
    <div className="st-ext">
      {s.rows.map((r: SettingsExtensionRow) => <ExtensionRow key={r.id} section={s.key} row={r} ops={ops} />)}
    </div>
  </Item>
);

/** 辅助模型“现在：…”那一行：点名了 Harness、模型也用得上时，按钮上已经写着同样的 Harness · 模型 · 思考预算，不再念一遍；
 * 自动（按钮只写“自动（跟随管家）”）、不用模型、用不了时照写 */
const assistNow = (a: NonNullable<SettingsConfigPage['assist']>): string => {
  const named: boolean = a.rows.some((r: SettingsRow) => role(r.key) === 'model');
  const words: string = a.words ?? '';
  return named && words.startsWith('现在：') ? '' : words;
};

/** 辅助模型名字旁边那一短句：它管哪几件事（只写名字，怎么挑在悬停提示里） */
const ASSIST_FOR = '分流、整理专项、自动记记忆';

/** 「模型」（原「配置」，T1001 改名：设置里不再套一个配置）：谁用哪个模型，一张卡一行一个角色——新话题、子 Agent（只在用
 * Claude Code 时 Covey 才推）、管家和负责人（压缩阈值在它的弹层里）、代答（代答页挪过来，有代答才有）、辅助模型（下面常开
 * 最近一次）。每行只有名字和按钮：说明进悬停提示，生效时机在保存回执和弹层底部 */
export const ConfigTab: React.FC<{ p: SettingsConfigPage; proxy?: SettingsProxyPage; ops: Ops }> = ({ p, proxy, ops }) => {
  const now: number = Math.floor(useTick(30000));
  const topicModel: SettingsRow[] = p.topic.rows.filter(isModelRow);
  const topicEff: string = whenLine(topicModel);
  const assistEff: string = whenLine(p.assist?.rows ?? []);
  const proxyRows: SettingsRow[] = proxy?.rows ?? [];
  const proxyEff: string = whenLine(proxyRows);
  const assistWords: string = p.assist ? assistNow(p.assist) : '';
  return (
    <>
      <div className="st-list st-card">
        <Item label={p.topic.title} hint={p.topic.note}>
          <ModelPicker title={`${p.topic.title}默认的模型`} rows={topicModel} layout={TOPIC_LAYOUT} ops={ops} eff={topicEff} next={modelRowsOf(p.next?.topic)} />
        </Item>
        {p.topic.rows.filter((r: SettingsRow) => !isModelRow(r)).map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} />)}
        {p.more.map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} hint={p.more_note} />)}
        <RolesItems main={p.main} lead={p.lead} ops={ops} next={inPickerOf(p.next?.main)} />
        {proxyRows.length ? (
          <Item label="代答" hint="新联系人立即生效，已有对话空闲时切换">
            <ModelPicker title="代答话题的模型" rows={proxyRows} layout={PROXY_LAYOUT} ops={ops} mk={proxyMk} eff={proxyEff} next={proxy?.next} />
          </Item>
        ) : null}
        {p.assist ? (
          <>
            <Item label={p.assist.title} hint={p.assist.note} desc={ASSIST_FOR}
              extra={assistWords ? <div className="st-item-d st-now">{assistWords}</div> : null}>
              <ModelPicker title={`${p.assist.title}`} rows={p.assist.rows} layout={ASSIST_LAYOUT} ops={ops} eff={assistEff} next={p.next?.assist} />
            </Item>
            <RecentRuns lines={recentLines(p.assist.recent, now)} />
          </>
        ) : null}
        {(p.extensions ?? []).map((s: SettingsExtensionSection) => <ExtensionItem key={s.key} s={s} ops={ops} />)}
      </div>
      {p.reminders?.length ? (
        <>
          <h3 className="st-h">提醒与汇总</h3>
          <div className="st-list st-card">
            {p.reminders.map((r: SettingsRow) => <TimeRow key={r.key} row={r} ops={ops} />)}
          </div>
        </>
      ) : null}
      {p.topic.start_note ? <Note text={p.topic.start_note} /> : null}
      {p.topic.trusted ? <Trusted items={p.topic.trusted} ops={ops} /> : null}
    </>
  );
};

// compat(v21 的新话题页、管家页和已下线的群聊页，L4)：旧 Covey 推 topic、main、groups 页时照旧画；retire when 在用的 Covey 都报到 ≥ v22、且都是群聊页下线之后的版本（版本握手），再预告一个版本后删
export const MainTab: React.FC<{ p: SettingsMainPage; ops: Ops }> = ({ p, ops }) => (
  <>
    <Top summary={p.summary} />
    <Rows
      rows={p.rows}
      ops={ops}
     
      head={p.harness ? <div className="st-r"><div className="st-l">Harness</div><div className="st-c"><div className="st-ro"><span className="st-val">{p.harness}</span></div></div></div> : undefined}
    />
    {p.more?.length ? (
      <>
        <h3 className="st-h">更多</h3>
        <Rows rows={p.more} ops={ops} />
      </>
    ) : null}
    <Note text={p.note} />
    <Note text={p.locked} />
  </>
);
