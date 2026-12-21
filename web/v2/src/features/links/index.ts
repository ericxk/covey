export {
  MAX_TOPIC_NUMBER,
  QUESTION_SOURCE_TOPICS_MAX,
  QUESTION_SUMMARY_MAX_CHARS,
  TOPIC_NUM_RE,
  INLINE_CODE_TOPIC_RE,
  splitTopicRefs,
  extractTopicNumbers,
  isInteractiveClickTarget,
  resolveFiveLevelQuestionSources,
} from './topicRef';
export type {
  TopicTextSegment,
  QuestionSourceTopic,
  FiveLevelSourceInput,
  ResolvedQuestionSources,
} from './topicRef';

export { TopicChip } from './TopicChip';
export type { TopicChipProps } from './TopicChip';

export { TopicText } from './TopicText';
export type { TopicTextProps } from './TopicText';
