/**
 * 归一化 EntityStore 的顶层切片与索引类型定义。
 */
import type {
  AccountEntity,
  BridgeStatus,
  CheckpointEntity,
  MemoryEntity,
  PageOpEntity,
  PluginEntity,
  ProjectEntity,
  QuestionEntity,
  TimerEntity,
  TopicDeskEntity,
  TopicEntity,
  TurnEntity,
  TurnLiveState,
  WsEntityType,
} from '@v2/shared';
import type { WsConnState } from '@v2/net';

export interface EntityRecordMap {
  topic: TopicEntity;
  topic_desk: TopicDeskEntity;
  project: ProjectEntity;
  turn: TurnEntity;
  question: QuestionEntity;
  checkpoint: CheckpointEntity;
  page_op: PageOpEntity;
  timer: TimerEntity;
  account: AccountEntity;
  memory: MemoryEntity;
  plugin: PluginEntity;
}

export type AnyEntity = EntityRecordMap[WsEntityType];

export interface BridgeMeta {
  bridge: BridgeStatus | null;
  receivedAt: number;
}

export interface ConnMeta {
  connState: WsConnState;
  graceUntil: number;
  hubRev: string;
  bootstrapped: boolean;
  resyncAttempts: number;
  resyncError?: string;
}

export interface CursorMeta {
  botId: string;
  generation: string;
  seq: number;
  headSeq: number;
  minSeq: number;
  bootstrapEpoch: number;
}

export interface StoreMeta extends ConnMeta, CursorMeta {}

export interface TurnLiveEntry {
  topic_id: string;
  job_key: string;
  track: number;
  live_state: TurnLiveState;
  updated_at: number;
}

export type RightRailSlot = null | 'topic_ctx' | 'runtime' | 'notes' | 'panel' | 'branch';

export interface RightRailState {
  slot: RightRailSlot;
  targetId: string;
  splitMode: boolean;
  title?: string;
  meta?: Record<string, unknown>;
}

export interface WorkTab {
  id: string;
  path: string;
  title: string;
  kind: 'cockpit' | 'butler' | 'topic' | 'project' | 'browser' | 'settings' | 'other';
  preview: boolean;
  topicNumber?: number | null;
}

export type ThemeMode = 'light' | 'dark';
export type ThemePreference = 'light' | 'dark' | 'system';
export type DensityMode = 'comfortable' | 'compact';

export interface ShellUiState {
  theme: ThemeMode;
  themePreference: ThemePreference;
  density: DensityMode;
  mobileSidebarOpen: boolean;
  commandPaletteOpen: boolean;
  tabs: readonly WorkTab[];
  activeTabId: string | null;
  expandedProjects: Readonly<Record<string, boolean>>;
}

export interface StoreIndices {
  byNumber: ReadonlyMap<number, string>;
  deskTopicIds: readonly string[];
  pinnedTopicIds: readonly string[];
  allTopicIds: readonly string[];
  projectIds: readonly string[];
  projectTopicIds: ReadonlyMap<string, readonly string[]>;
  topicTurnIds: ReadonlyMap<string, readonly string[]>;
  activeRunIds: readonly string[];
  pendingQuestionIds: readonly string[];
  topicQuestionIds: ReadonlyMap<string, readonly string[]>;
  topicPageOpIds: ReadonlyMap<string, readonly string[]>;
  allPageOpIds: readonly string[];
  accountIds: readonly string[];
  timerIds: readonly string[];
}

export const MAX_WORK_TABS = 12;

export const EMPTY_RIGHT_RAIL: RightRailState = Object.freeze({
  slot: null,
  targetId: '',
  splitMode: false,
});

export function createInitialBridgeMeta(): BridgeMeta {
  return {
    bridge: null,
    receivedAt: 0,
  };
}

export function createInitialConnMeta(): ConnMeta {
  return {
    connState: 'idle',
    graceUntil: 0,
    hubRev: '',
    bootstrapped: false,
    resyncAttempts: 0,
  };
}

export function createInitialCursorMeta(): CursorMeta {
  return {
    botId: '',
    generation: '',
    seq: 0,
    headSeq: 0,
    minSeq: 0,
    bootstrapEpoch: 0,
  };
}

export function createInitialMeta(): StoreMeta {
  return {
    ...createInitialCursorMeta(),
    ...createInitialConnMeta(),
  };
}

export function createInitialShellUi(
  theme: ThemeMode = 'light',
  themePreference: ThemePreference = theme,
  density: DensityMode = 'comfortable',
): ShellUiState {
  return {
    theme,
    themePreference,
    density,
    mobileSidebarOpen: false,
    commandPaletteOpen: false,
    tabs: [
      {
        id: 'cockpit',
        path: '/',
        title: '任务列表',
        kind: 'cockpit',
        preview: false,
      },
    ],
    activeTabId: 'cockpit',
    expandedProjects: {},
  };
}
