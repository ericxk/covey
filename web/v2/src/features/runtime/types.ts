/**
 * 第一步运行态辅助类型。
 */
export interface TopicFilterState {
  query: string;
  status: 'all' | 'waiting' | 'running' | 'queued' | 'stopped' | 'done' | 'cancelled';
}
