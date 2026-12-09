/** 设置页的模型按钮（从 Settings.tsx 搬出来，T1171）：一行一颗按钮，点开弹层里是联动的格子。 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { SettingsRow } from '@shared/api.interface';
import { useSettings } from '@client/src/hooks/use-workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { Receipt, type Ops, type Phase } from '../settingsOps';
import { portalRoot, useFloatingPop } from '../useFloatingPop';
import { formatFollowRow, formatModelRow, pickerLine, providerNameOf } from '../modelName';
import { role, Grid, Eff } from './parts';

/** 选模型：按钮上写 Harness ·（不是自带的供应商）· 模型 · 思考预算，点开弹层里是原来的联动格子（Harness → 供应商 → 模型 → 思考预算），点外面或 Esc 收起 */
export const ModelPicker: React.FC<{ title: string; rows: SettingsRow[]; layout: string[][]; ops: Ops; eff?: string; mk?: (row: SettingsRow, option: string) => Record<string, unknown>; next?: Record<string, SettingsRow[]> }> = ({ title, rows: pushed, layout, ops, eff, mk, next }) => {
  const [open, setOpen] = useState<boolean>(false);
  // 换 Harness（T1001）：Covey 推来的 next 里有这个 Harness 选了以后的整组行，点了马上换上，不等保存和推送；
  // 推来的快照里 Harness 已经是它了，或这次保存没成，就回到快照
  const [ahead, setAhead] = useState<{ key: string; option: string; rows: SettingsRow[] } | null>(null);
  const aheadOn: boolean = !!ahead && pushed.find((r: SettingsRow) => r.key === ahead.key)?.current !== ahead.option
    && ops.st[ahead.key]?.phase !== 'failed';
  useEffect(() => {
    if (ahead && !aheadOn) setAhead(null);
  }, [ahead, aheadOn]);
  const rawRows: SettingsRow[] = aheadOn && ahead ? ahead.rows : pushed;
  // 模型名统一整理（去路由前缀和日期尾巴），新话题各行的空项“不固定（跟上次：…）”里的模型名也一样
  const rows: SettingsRow[] = rawRows.map((r: SettingsRow) => (role(r.key) === 'model' ? formatModelRow(r) : role(r.key) ? formatFollowRow(r) : r));
  const picked = (row: SettingsRow, option: string): void => {
    const found: SettingsRow[] | undefined = role(row.key) === 'harness' ? next?.[option] : undefined;
    setAhead(found ? { key: row.key, option, rows: found } : null);
  };
  const desktop: boolean = useIsDesktop();
  const box = useRef<HTMLDivElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  const close = useCallback(() => setOpen(false), []);
  const popStyle = useFloatingPop({
    open,
    enabled: desktop,
    triggerRef: box,
    popRef: pop,
    width: 440,
    estHeight: 340,
    align: 'right',
    onClose: close,
  });
  useEffect(() => {
    if (!open || desktop) return undefined;
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('keydown', esc);
    return () => document.removeEventListener('keydown', esc);
  }, [open, desktop]);
  const of = (r: string): SettingsRow | undefined => rows.find((x: SettingsRow) => role(x.key) === r);
  const harnessRow: SettingsRow | undefined = of('harness') ?? rows[0];
  const providerRow: SettingsRow | undefined = of('provider');
  // 供应商固定时写它在模型名里的叫法（Flux；Harness 自带的不写），和开新话题、话题页头一个叫法
  const models = useSettings().data?.data?.launch?.models;
  const providerName: string = providerRow?.current ? providerNameOf(models, harnessRow?.current ?? '', providerRow.current) : '';
  const { head, rest: line } = pickerLine({ harness: harnessRow, provider: providerRow, model: of('model'), effort: of('effort') }, providerName);
  // 管家和负责人的压缩阈值收在它的弹层里（T1001），按钮上写一段“压缩 30 万”
  const compact: SettingsRow | undefined = rows.find((x: SettingsRow) => x.key === 'compact');
  const rest: string[] = [...line, compact ? `压缩 ${compact.text}` : ''].filter((t: string) => t.length > 0);
  const saving: boolean = rows.some((r: SettingsRow) => ops.st[r.key]?.phase === 'saving');
  const bad: Phase | undefined = rows.map((r: SettingsRow) => ops.st[r.key]).find((x: Phase | undefined) => x?.phase === 'failed' || x?.phase === 'late');
  return (
    <div className="st-pickw" ref={box}>
      <button type="button" className={`st-pick${open ? ' on' : ''}`} aria-expanded={open} aria-label={`${title}：${[head, ...rest].join('，')}`} onClick={() => setOpen(!open)}>
        <b>{head}</b>
        {rest.map((t: string, i: number) => <span key={`${i}-${t}`} className="st-pick-r"><i>·</i>{t}</span>)}
        {saving ? <em className="st-pick-s">保存中</em> : null}
      </button>
      {/* 手机上弹层是贴底的一张卡（T1022），电脑上通过 Portal 挂在 .cv 顶层并做安全边界防裁切 */}
      {open && !desktop ? <div className="st-scrim" aria-hidden="true" onClick={() => setOpen(false)} /> : null}
      {open
        ? desktop
          ? createPortal(
              <div
                ref={pop}
                className="st-popx st-popx-portal"
                role="dialog"
                aria-label={title}
                data-testid="model-picker-pop"
                style={popStyle ?? { position: 'fixed', left: 8, top: 8, width: 440, zIndex: 70, visibility: 'hidden' }}
              >
                <div className="st-popx-h">{title}</div>
                <Grid rows={rows} layout={layout} ops={ops} mk={mk} ahead={aheadOn} onPicked={picked} />
                <Eff text={eff ?? ''} />
              </div>,
              portalRoot(),
            )
          : (
            <div className="st-popx" role="dialog" aria-label={title} data-testid="model-picker-pop">
              <div className="st-popx-h">{title}</div>
              <Grid rows={rows} layout={layout} ops={ops} mk={mk} ahead={aheadOn} onPicked={picked} />
              <Eff text={eff ?? ''} />
            </div>
          )
        : null}
      {!open && bad ? <Receipt s={bad} cell /> : null}
    </div>
  );
};
