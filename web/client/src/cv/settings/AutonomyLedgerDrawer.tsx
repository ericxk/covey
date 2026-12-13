/** 托管页头「近 7 天记录」抽屉入口：桌面端从右侧滑出，手机端从底部升起，不在设置主屏常驻占位。 */
import React, { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { History } from 'lucide-react';
import type { AutonomyRecentItem, SettingsConfigPage } from '@shared/api.interface';
import { Badge, TopicTag } from '@/components/ui/badge';
import { Button, IconButton } from '@/components/ui/button';
import { Drawer, DrawerContent } from '@/components/ui/drawer';
import { AutoControlActions } from '../AutoControlActions';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useTick } from '../ui';
import {
  LEVEL_LABEL,
  formatRelativeRecent,
  recentSummary,
  resolveAutonomyState,
} from '../autonomy';

const LEDGER_PREVIEW_COUNT = 8;

const recentStateTone = (state: AutonomyRecentItem['state']): 'brand' | 'ok' | 'warn' | 'err' | 'neutral' => {
  if (state === 'running') return 'brand';
  if (state === 'done') return 'ok';
  if (state === 'failed') return 'err';
  if (state === 'stopped' || state === 'overridden') return 'warn';
  return 'neutral';
};

export const AutonomyLedgerTrigger: React.FC<{
  config?: SettingsConfigPage;
  compact?: boolean;
}> = ({ config, compact = false }) => {
  const desktop: boolean = useIsDesktop();
  const [open, setOpen] = useState<boolean>(false);
  const [expanded, setExpanded] = useState<boolean>(false);
  const [openedAt, setOpenedAt] = useState<number>(() => Date.now() / 1000);
  const tickNow: number = useTick(open ? 30000 : 0);
  const now: number = Math.max(tickNow, openedAt);

  const handleOpenChange = (next: boolean): void => {
    if (next) setOpenedAt(Date.now() / 1000);
    setOpen(next);
  };

  const state = useMemo(() => resolveAutonomyState(config, now), [config, now]);
  const recSum = useMemo(
    () => recentSummary(state.recent, state.recentTotal, now, state.recentSupported),
    [state.recent, state.recentTotal, now, state.recentSupported],
  );
  const shown: readonly AutonomyRecentItem[] = expanded
    ? state.recent
    : state.recent.slice(0, LEDGER_PREVIEW_COUNT);
  const hiddenCount: number = Math.max(0, state.recent.length - shown.length);
  const badgeCount: number = state.recentTotal || state.recent.length;

  return (
    <>
      {compact ? (
        <IconButton
          type="button"
          variant="quiet"
          size="md"
          label={badgeCount > 0 ? `近 7 天记录（${badgeCount} 笔）` : '近 7 天记录'}
          className="aut-m-info-btn"
          data-testid="autonomy-ledger-trigger"
          onClick={() => handleOpenChange(true)}
        >
          <History aria-hidden="true" />
        </IconButton>
      ) : (
        <Button
          type="button"
          variant="quiet"
          size="sm"
          className="aut-head-btn"
          data-testid="autonomy-ledger-trigger"
          onClick={() => handleOpenChange(true)}
        >
          <History aria-hidden="true" />
          <span>近 7 天记录</span>
          {badgeCount > 0 ? (
            <span
              className={`aut-ledger-cnt${recSum.runningCount > 0 ? ' is-live' : ''}`}
              data-testid="autonomy-ledger-count"
            >
              {badgeCount}
            </span>
          ) : null}
        </Button>
      )}

      <Drawer open={open} onOpenChange={handleOpenChange} side={desktop ? 'right' : 'bottom'}>
        <DrawerContent
          title="近 7 天自动推进记录"
          className="aut-ledger-drawer"
          data-testid="autonomy-ledger-panel"
        >
          <div className="aut-drawer-sub">
            <span>{recSum.empty ? recSum.title : `${recSum.title}，随时可停下来或改选`}</span>
            {!recSum.empty ? (
              <Badge tone={recSum.runningCount > 0 ? 'brand' : 'neutral'} className="aut-ledger-cnt">
                {recSum.runningCount > 0 ? `${recSum.runningCount} 笔在做` : '全部已收尾'}
              </Badge>
            ) : null}
          </div>

          {!state.recentSupported ? (
            <div className="aut-empty-note">当前服务版本暂未推送近期自动推进记录，仍可在早晚汇总与话题页核对。</div>
          ) : state.recent.length === 0 ? (
            <div className="aut-empty-note" data-testid="autonomy-audit-empty">
              近 7 天没有自动推进过问题卡。开启周期时段或临时窗后，每笔按推荐继续的记录都会列在这里。
            </div>
          ) : (
            <>
              <div className="aut-drawer-list" data-testid="autonomy-ledger-list">
                {shown.map((item) => {
                  const slotLabel: string = item.label || (item.mode === 'night' ? '夜间' : '忙碌托管');
                  const lvLabel: string = item.level ? LEVEL_LABEL[item.level] : '';
                  return (
                    <article key={item.token} className="aut-drawer-item" data-testid="autonomy-audit-item">
                      <div className="aut-ledger-top">
                        <div className="aut-ledger-twrap">
                          {typeof item.topic_number === 'number' ? <TopicTag number={item.topic_number} /> : null}
                          <Link
                            to={`/topics/${encodeURIComponent(item.topic_key)}`}
                            className="aut-ledger-topic ui-hit"
                            title={item.title}
                            onClick={() => setOpen(false)}
                          >
                            <span className="aut-ledger-ttext">{item.title || '未命名话题'}</span>
                          </Link>
                        </div>
                        {item.state_label ? (
                          <Badge tone={recentStateTone(item.state)} className="aut-st-tag">
                            {item.state_label}
                          </Badge>
                        ) : null}
                      </div>
                      {item.pick ? (
                        <div className="aut-ledger-pick">
                          <b>自动选了：</b>
                          <span>{item.pick}</span>
                        </div>
                      ) : null}
                      <div className="aut-ledger-foot">
                        <div className="aut-ledger-meta">
                          <Badge tone={item.mode === 'night' ? 'brand' : 'warn'} className="aut-mode-tag">
                            {slotLabel}
                          </Badge>
                          {lvLabel ? (
                            <Badge tone={item.level === 'trust' ? 'warn' : 'neutral'} className="aut-lvl-tag">
                              {lvLabel}
                            </Badge>
                          ) : null}
                          <span className="aut-ledger-when">{formatRelativeRecent(item.at, now)}</span>
                        </div>
                        <AutoControlActions
                          token={item.token}
                          topicKey={item.topic_key}
                          control={item}
                          compact
                        />
                      </div>
                    </article>
                  );
                })}
              </div>

              {hiddenCount > 0 ? (
                <Button
                  type="button"
                  variant="quiet"
                  size="sm"
                  className="aut-ledger-more"
                  data-testid="autonomy-ledger-expand"
                  onClick={() => setExpanded(true)}
                >
                  展开其余 {hiddenCount} 笔
                </Button>
              ) : expanded && state.recent.length > LEDGER_PREVIEW_COUNT ? (
                <Button
                  type="button"
                  variant="quiet"
                  size="sm"
                  className="aut-ledger-more"
                  onClick={() => setExpanded(false)}
                >
                  收起到最新 {LEDGER_PREVIEW_COUNT} 笔
                </Button>
              ) : null}

              <div className="aut-ledger-foot-note">
                <span>
                  {recSum.truncated
                    ? `仅展示最新 ${state.recent.length} 笔，近 7 天共 ${state.recentTotal} 笔`
                    : '点话题名直达对话核对上下文'}
                </span>
                <span>早晚汇总照常附账单</span>
              </div>
            </>
          )}
        </DrawerContent>
      </Drawer>
    </>
  );
};
