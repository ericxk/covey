/** 托管 v2「周期生效时段」通纸列表（原生通纸行列表）：
 *  去掉 24 小时斜纹时间轴与每行冗余删除图标，回归设置页标准 .st-sec / .st-list.st-card 极简发丝线行列表；
 *  删除动作收进编辑弹窗底部两步确认，多条时段重叠时仅在必要时展示一行保守生效提示。 */
import React, { useMemo, useState } from 'react';
import { AlertTriangle, Plus } from 'lucide-react';
import type { AutonomySchedule } from '@shared/api.interface';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/ui/input';
import { Receipt, type Ops } from '../settingsOps';
import {
  LEVEL_LABEL,
  autonomyScheduleRemovePayload,
  autonomyScheduleSavePayload,
  describeAutonomyOverlaps,
  effectiveScheduleLevel,
  formatScheduleDays,
  parseClockMinutes,
  type AutonomyV2State,
  type AutonomyViewState,
} from '../autonomy';
import { ScheduleEditorDialog } from './AutonomyDialogs';

export const AutonomySchedulePanel: React.FC<{
  state: AutonomyViewState;
  v2: AutonomyV2State;
  editable: boolean;
  ops: Ops;
}> = ({ state, v2, editable, ops }) => {
  const schedOp = ops.st.autonomy_schedule;
  const schedSaving: boolean = schedOp?.phase === 'saving';

  const [dialogOpen, setDialogOpen] = useState<boolean>(false);
  const [editingSched, setEditingSched] = useState<AutonomySchedule | null>(null);

  const overlapItems = useMemo(
    () => describeAutonomyOverlaps(v2.schedules, v2.overlaps, v2.defaultLevel),
    [v2.schedules, v2.overlaps, v2.defaultLevel],
  );
  const existingIds: string[] = useMemo(() => v2.schedules.map((s) => s.id), [v2.schedules]);
  const full: boolean = v2.schedules.length >= v2.schedulesMax;

  const openAdd = (): void => {
    if (!editable || full) return;
    setEditingSched(null);
    setDialogOpen(true);
  };

  const openEdit = (sched: AutonomySchedule): void => {
    if (!editable) return;
    setEditingSched(sched);
    setDialogOpen(true);
  };

  const toggleSchedule = (sched: AutonomySchedule, next: boolean): void => {
    if (!editable || schedSaving) return;
    void ops.run('autonomy_schedule', autonomyScheduleSavePayload({ ...sched, enabled: next }));
  };

  const saveSchedule = (schedule: AutonomySchedule): void => {
    setDialogOpen(false);
    setEditingSched(null);
    void ops.run('autonomy_schedule', autonomyScheduleSavePayload(schedule));
  };

  const removeSchedule = (id: string): void => {
    setDialogOpen(false);
    setEditingSched(null);
    void ops.run('autonomy_schedule', autonomyScheduleRemovePayload(id));
  };

  return (
    <section className="st-sec" aria-labelledby="aut-sec-sched" data-testid="autonomy-schedule-panel">
      <div className="st-sec-head">
        <h3 className="st-h" id="aut-sec-sched">周期生效时段</h3>
        {editable ? (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            className="aut-add-sched-btn"
            data-testid="autonomy-add-schedule"
            disabled={schedSaving || full}
            title={full ? `周期时段最多保留 ${v2.schedulesMax} 条，请先删掉一条再新增` : '新增一条周期托管时段'}
            onClick={openAdd}
          >
            <Plus aria-hidden="true" />
            <span>{full ? `已满 ${v2.schedulesMax} 条` : '添加时段'}</span>
          </Button>
        ) : null}
      </div>

      {overlapItems.length > 0 ? (
        <div className="aut-overlap-note" role="status" data-testid="autonomy-overlap-banner">
          <AlertTriangle aria-hidden="true" />
          <div className="aut-overlap-body">
            {overlapItems.map((ov) => (
              <div key={ov.key}>
                「{ov.labelA}（{ov.rangeA}）」与「{ov.labelB}（{ov.rangeB}）」有重叠，重叠区间按更保守规则生效（取{ov.saferLevelLabel}档与更长等待）。
              </div>
            ))}
          </div>
        </div>
      ) : null}

      {v2.schedules.length === 0 ? (
        <div className="st-list st-card">
          <div className="aut-empty-inline" data-testid="autonomy-schedules-empty">
            还没有周期托管时段。点右上角「添加时段」新建，或直接在顶部按需开启临时托管。
          </div>
        </div>
      ) : (
        <div className="st-list st-card" data-testid="autonomy-schedule-list">
          {v2.schedules.map((sched) => {
            const sMin = parseClockMinutes(sched.start, false);
            const eMin = parseClockMinutes(sched.end, true);
            const overnight: boolean = sMin !== null && eMin !== null && sMin > eMin;
            const effLevel = effectiveScheduleLevel(sched, v2.defaultLevel);
            const overlapped: boolean = v2.overlapIdSet.has(sched.id);
            const levelText: string = sched.level
              ? (effLevel !== sched.level ? `按默认取${LEVEL_LABEL[effLevel]}` : `仅${LEVEL_LABEL[sched.level]}`)
              : '跟随默认';
            const waitText: string = sched.wait_minutes !== null ? `等 ${sched.wait_minutes} 分钟` : '';
            const metaParts: string[] = [formatScheduleDays(sched.days), levelText, ...(waitText ? [waitText] : [])];

            return (
              <div
                key={sched.id}
                className="st-item aut-keep-row"
                data-testid={`autonomy-schedule-item-${sched.id}`}
              >
                <div className="st-item-t">
                  <div className="st-item-l aut-sched-tline">
                    <span>{sched.label}</span>
                    <span className="aut-sched-time">{sched.start}–{sched.end}</span>
                    {overnight ? <span className="aut-sched-tag aut-mini-chip">跨次日</span> : null}
                    {overlapped ? <Badge tone="warn" className="aut-sched-tag">有重叠</Badge> : null}
                  </div>
                  <div className="st-item-d">{metaParts.join(' · ')}</div>
                </div>
                <div className="st-item-c aut-sched-ctl">
                  {editable ? (
                    <Button
                      type="button"
                      variant="quiet"
                      size="sm"
                      className="aut-sched-edit-btn"
                      data-testid={`autonomy-sched-edit-${sched.id}`}
                      disabled={schedSaving}
                      onClick={() => openEdit(sched)}
                    >
                      编辑
                    </Button>
                  ) : null}
                  <Switch
                    checked={sched.enabled}
                    disabled={!editable || schedSaving}
                    aria-label={`开关周期时段 ${sched.label}`}
                    data-testid={`autonomy-sched-toggle-${sched.id}`}
                    onCheckedChange={(next: boolean) => toggleSchedule(sched, next)}
                  />
                </div>
              </div>
            );
          })}
        </div>
      )}

      <Receipt s={schedOp} />

      <ScheduleEditorDialog
        open={dialogOpen}
        editing={editingSched}
        existingIds={existingIds}
        defaultLevel={v2.defaultLevel}
        quietSpan={state.quietSpan}
        busy={schedSaving}
        onClose={() => { setDialogOpen(false); setEditingSched(null); }}
        onSave={saveSchedule}
        onDelete={editable ? removeSchedule : undefined}
      />
    </section>
  );
};
