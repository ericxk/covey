import React, { useEffect, useMemo, useState } from 'react';
import { Check, EyeOff, Image as ImageIcon, ImageOff, Loader2, RotateCw, ZoomIn } from 'lucide-react';
import type { QuestionItem, QuestionOption } from '@shared/api.interface';
import { notLoaded, type Got } from './imageGot';
import { Lightbox, useImage, useNear } from './TurnImages';
import { collectSampleGallery, type QuestionSampleEntry } from './questionDecision';
import { TopicText } from './TopicChip';

const TEXT_ONLY_PREF_KEY = 'covey.qSamplesTextOnly';
const TEXT_ONLY_EVENT = 'covey:qSamplesTextOnly';

function readTextOnlyPref(): boolean {
  try {
    return typeof window !== 'undefined' && window.sessionStorage.getItem(TEXT_ONLY_PREF_KEY) === '1';
  } catch {
    return false;
  }
}

function writeTextOnlyPref(on: boolean): void {
  try {
    if (typeof window !== 'undefined') {
      window.sessionStorage.setItem(TEXT_ONLY_PREF_KEY, on ? '1' : '0');
      window.dispatchEvent(new Event(TEXT_ONLY_EVENT));
    }
  } catch {
    // 无痕模式或存储受限时静默忽略
  }
}

const SampleImagePreview: React.FC<{
  entry: QuestionSampleEntry;
  onOpen: () => void;
}> = ({ entry, onOpen }) => {
  const { sample } = entry;
  const [ref, near] = useNear<HTMLDivElement>();
  const readyId: string | undefined = sample.image_id && !sample.gone ? sample.image_id : undefined;
  const [got, again, onBroken] = useImage(readyId, 'thumb', near && Boolean(readyId));

  if (sample.pending && !readyId) {
    return (
      <div ref={ref} className="q-smp-stage is-pending" data-testid={`question-sample-pending-${entry.optionIndex}`}>
        <Loader2 className="q-smp-spin" aria-hidden="true" />
        <span>样张同步中…</span>
      </div>
    );
  }
  if (!readyId && sample.note) {
    return (
      <div ref={ref} className="q-smp-stage is-empty">
        <ImageOff aria-hidden="true" />
        <span>{sample.note}</span>
      </div>
    );
  }
  if (sample.gone || got === 'gone') {
    return (
      <div ref={ref} className="q-smp-stage is-empty">
        <ImageOff aria-hidden="true" />
        <span>{sample.note || '样张已过期或已清理'}</span>
      </div>
    );
  }
  if (notLoaded(got)) {
    return (
      <div ref={ref} className="q-smp-stage is-err">
        <ImageOff aria-hidden="true" />
        <span>样张加载失败</span>
        <button type="button" className="q-smp-retry" onClick={again}>
          <RotateCw aria-hidden="true" />
          <span>重试加载</span>
        </button>
      </div>
    );
  }
  const blob: Got | null = got;
  return (
    <div ref={ref} className="q-smp-stage">
      <button
        type="button"
        className="q-smp-thumb"
        data-testid={`question-sample-open-${entry.optionIndex}`}
        aria-label={`放大查看 ${entry.cleanLabel}`}
        onClick={onOpen}
      >
        {blob && typeof blob === 'object' ? (
          <img
            src={blob.url}
            alt={sample.caption || entry.cleanLabel}
            decoding="async"
            draggable={false}
            onError={onBroken}
          />
        ) : (
          <span className="q-smp-skel" aria-hidden="true" />
        )}
        <span className="q-smp-zoom" aria-hidden="true">
          <ZoomIn />
        </span>
      </button>
    </div>
  );
};

/** 网页问题卡原生多图样张对比区：
 *  - 桌面 2–3 列、手机 2 列并排展示；点图打开受鉴权全屏灯箱支持缩放与左右切换
 *  - 卡片底栏按钮与下方选项选中态同步，无需跳回飞书即可比选拍板
 *  - 右上角提供前端降级开关「仅看文字 / 展开样张」（会话内持久记忆并跨卡片同步），异常或网络受限时可一键退回紧凑链接列表 */
export const QuestionSamples: React.FC<{
  question: QuestionItem;
  pickedLabels: readonly string[];
  disabled: boolean;
  onPickOption: (option: QuestionOption) => void;
}> = ({ question, pickedLabels, disabled, onPickOption }) => {
  const [inlineOff, setInlineOff] = useState<boolean>(() => readTextOnlyPref());
  const [lightboxAt, setLightboxAt] = useState<number | null>(null);
  const gallery = useMemo(() => collectSampleGallery(question), [question]);

  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    const onSync = (): void => setInlineOff(readTextOnlyPref());
    window.addEventListener(TEXT_ONLY_EVENT, onSync);
    return () => window.removeEventListener(TEXT_ONLY_EVENT, onSync);
  }, []);

  if (!gallery.entries.length) return null;

  const toggleInlineOff = (): void => {
    const next: boolean = !inlineOff;
    writeTextOnlyPref(next);
    setInlineOff(next);
  };

  const hasImages: boolean = gallery.lightboxImages.length > 0;
  const cols: string = gallery.entries.length === 1
    ? '1'
    : gallery.entries.length === 3
      ? '3'
      : '2';

  return (
    <section className="q-smp" data-testid="question-samples" aria-label="样张对比">
      <div className="q-smp-hd">
        <span className="q-smp-hd-tx">
          <span>样张对比 · {gallery.entries.length} 版</span>
          {hasImages && !inlineOff ? <span className="q-smp-hd-sub">点图放大与左右切换</span> : null}
        </span>
        <button
          type="button"
          className="q-smp-toggle"
          data-testid="question-samples-toggle"
          aria-pressed={inlineOff}
          onClick={toggleInlineOff}
        >
          {inlineOff ? <ImageIcon aria-hidden="true" /> : <EyeOff aria-hidden="true" />}
          <span>{inlineOff ? '展开样张' : '仅看文字'}</span>
        </button>
      </div>

      {inlineOff ? (
        <ul className="q-smp-fallback" data-testid="question-samples-fallback">
          {gallery.entries.map((entry: QuestionSampleEntry) => {
            const selected: boolean = pickedLabels.includes(entry.option.label);
            const fallbackNote: string = entry.sample.note || '当前无法预览';
            const subText: string = entry.sample.caption || entry.sample.name || '';
            return (
              <li key={entry.option.label} className="q-smp-fb-row" data-selected={selected ? '1' : undefined}>
                <span className="q-smp-num">{entry.optionIndex + 1}</span>
                <span className="q-smp-fb-tx">
                  <span className="q-smp-fb-title" title={entry.cleanLabel}><TopicText text={entry.cleanLabel} /></span>
                  {subText ? (
                    <span className="q-smp-fb-sub" title={subText}><TopicText text={subText} /></span>
                  ) : null}
                </span>
                {entry.galleryIndex >= 0 ? (
                  <button
                    type="button"
                    className="q-smp-fb-btn"
                    data-testid={`question-sample-fb-open-${entry.optionIndex}`}
                    aria-label={`查看原图：${entry.cleanLabel}`}
                    onClick={() => setLightboxAt(entry.galleryIndex)}
                  >
                    <span>查看原图</span>
                  </button>
                ) : (
                  <span className="q-smp-fb-note"><TopicText text={fallbackNote} /></span>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <div className="q-smp-grid" data-cols={cols}>
          {gallery.entries.map((entry: QuestionSampleEntry) => {
            const selected: boolean = pickedLabels.includes(entry.option.label);
            const { sample } = entry;
            return (
              <article
                key={entry.option.label}
                className="q-smp-card"
                data-selected={selected ? '1' : undefined}
                data-testid={`question-sample-card-${entry.optionIndex}`}
              >
                {sample.kind === 'image' ? (
                  <SampleImagePreview
                    entry={entry}
                    onOpen={() => {
                      if (entry.galleryIndex >= 0) setLightboxAt(entry.galleryIndex);
                    }}
                  />
                ) : sample.kind === 'card' ? (
                  <div className="q-smp-card-preview">
                    {sample.title ? <div className="q-smp-cp-title"><TopicText text={sample.title} /></div> : null}
                    {sample.lines?.length ? (
                      <ul className="q-smp-cp-lines">
                        {sample.lines.map((line: string, idx: number) => (
                          <li key={idx}><TopicText text={line} /></li>
                        ))}
                      </ul>
                    ) : null}
                  </div>
                ) : (
                  <div className="q-smp-stage is-empty">
                    <ImageOff aria-hidden="true" />
                    <span><TopicText text={sample.note || '当前样张暂不支持在网页预览'} /></span>
                  </div>
                )}
                <div className="q-smp-foot">
                  <div className="q-smp-meta">
                    <span className="q-smp-num">{entry.optionIndex + 1}</span>
                    <span className="q-smp-title" title={entry.cleanLabel}><TopicText text={entry.cleanLabel} /></span>
                    {entry.recommended ? <span className="tag rec">推荐</span> : null}
                  </div>
                  {sample.caption ? (
                    <p className="q-smp-cap" title={sample.caption}><TopicText text={sample.caption} /></p>
                  ) : null}
                  <div className="q-smp-foot-act">
                    {sample.kind === 'image' && sample.source === 'device' ? (
                      <span className="q-smp-src-chip">设备同步</span>
                    ) : null}
                    <button
                      type="button"
                      className="q-smp-pick"
                      data-selected={selected ? '1' : undefined}
                      data-testid={`question-sample-pick-${entry.optionIndex}`}
                      aria-label={`选这版：${entry.cleanLabel}`}
                      aria-pressed={selected}
                      disabled={disabled}
                      onClick={() => onPickOption(entry.option)}
                    >
                      {selected ? <Check className="q-smp-pick-ic" aria-hidden="true" /> : null}
                      <span>选这版</span>
                    </button>
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      )}

      {lightboxAt !== null && gallery.lightboxImages.length > 0 ? (
        <Lightbox
          images={gallery.lightboxImages}
          at={lightboxAt}
          onAt={setLightboxAt}
          onClose={() => setLightboxAt(null)}
        />
      ) : null}
    </section>
  );
};
