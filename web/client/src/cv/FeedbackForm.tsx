/**
 * 一键反馈提交表单（数据约定 v107）：
 * - 分类选择、描述（≤ 2000 字，无话题时必填）、自动关联当前话题与失败轮次（可解绑）
 * - 截图选择/粘贴（≤ 3 张、≤ 10 MB、PNG/JPEG/WebP），复用 ImageAnnotator 默认马赛克打码
 * - 带截图强制勾选「已涂掉密钥与账号」后方可提交
 * - /api/uploads → POST /api/outbox?wait=8 → 轮询回执，done 后把 data.feedback 插到「我的反馈」最前
 */
import React, { Suspense, lazy, useCallback, useEffect, useRef, useState } from 'react';
import { ErrorBoundary } from 'react-error-boundary';
import { useQueryClient } from '@tanstack/react-query';
import { AlertCircle, CheckCircle2, ImagePlus, Info, Paintbrush, Trash2, Unlink } from 'lucide-react';
import type { FeedbackCategory, FeedbackData, FeedbackItem, SayFile } from '@shared/api.interface';
import {
  fetchOutboxStatus,
  postOutbox,
  uploadDone,
  uploadPart,
  uploadStart,
  type FeedbackFetchResult,
} from '@client/src/api/workbench';
import { FEEDBACK_KEY } from '@client/src/hooks/use-workbench';
import { Button } from '@/components/ui/button';
import {
  buildFeedbackOutboxRequest,
  classifyFeedbackError,
  countChars,
  formatFeedbackBytes,
  mergeFeedbackItem,
  newFeedbackOpId,
  resolveFeedbackCategories,
  resolveFeedbackLimits,
  submitFeedbackOp,
  uploadFeedbackFile,
  validateFeedbackFile,
  validateFeedbackForm,
} from './feedback';
import './feedback.css';

const LazyImageAnnotator = lazy(() => import('./ImageAnnotator').then((m) => ({ default: m.ImageAnnotator })));

interface PendingShot {
  uid: string;
  file: File;
  previewUrl: string;
  annotated: boolean;
  uploaded: SayFile | null;
}

export interface FeedbackFormProps {
  /** 从外部传入或自动解析出的初始话题上下文 */
  initialTopicKey: string;
  initialTopicLabel: string;
  initialJobId?: number;
  initialCategory: FeedbackCategory;
  /** 从服务端 GET /api/feedback 拿到的最新分类与限额（无数据时用默认常量） */
  serverData?: FeedbackData | null;
  /** 列表页签是否可用（404 旧服务端时为 false） */
  listAvailable: boolean;
  onSubmitted?: (item: FeedbackItem | null) => void;
  onSubmittingChange?: (busy: boolean) => void;
  onViewList?: (highlightId?: string) => void;
  onClose?: () => void;
}

let shotUidSeq = 0;

export const FeedbackForm: React.FC<FeedbackFormProps> = ({
  initialTopicKey,
  initialTopicLabel,
  initialJobId,
  initialCategory,
  serverData,
  listAvailable,
  onSubmitted,
  onSubmittingChange,
  onViewList,
  onClose,
}) => {
  const qc = useQueryClient();
  const limits = resolveFeedbackLimits(serverData);
  const categories = resolveFeedbackCategories(serverData);

  const [category, setCategory] = useState<FeedbackCategory>(initialCategory);
  const [text, setText] = useState<string>('');
  const [attachTopic, setAttachTopic] = useState<boolean>(Boolean(initialTopicKey));
  const [shots, setShots] = useState<PendingShot[]>([]);
  const [masked, setMasked] = useState<boolean>(false);
  const [annotatingUid, setAnnotatingUid] = useState<string | null>(null);
  const [fileError, setFileError] = useState<string>('');

  const [submitting, setSubmitting] = useState<boolean>(false);
  const [stageText, setStageText] = useState<string>('');
  const [submitNotice, setSubmitNotice] = useState<{ kind: 'err' | 'warn'; text: string } | null>(null);
  const [doneResult, setDoneResult] = useState<{ message: string; item: FeedbackItem | null } | null>(null);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  // 同一份草稿共用同一个 op_id：超时或断网重试时沿用旧号防重复建单，成功、明确失败或重置草稿后才换新号
  const draftOpIdRef = useRef<string>('');
  const shotsRef = useRef<PendingShot[]>([]);
  shotsRef.current = shots;

  useEffect(() => {
    onSubmittingChange?.(submitting);
  }, [submitting, onSubmittingChange]);

  useEffect(() => {
    return () => {
      onSubmittingChange?.(false);
      abortRef.current?.abort();
      for (const s of shotsRef.current) URL.revokeObjectURL(s.previewUrl);
    };
  }, [onSubmittingChange]);

  const effectiveTopicKey: string = attachTopic ? initialTopicKey : '';
  const effectiveJobId: number | undefined = attachTopic && initialTopicKey ? initialJobId : undefined;
  const charCount: number = countChars(text.trim());
  const overLimit: boolean = charCount > limits.text;
  const formError: string = validateFeedbackForm(
    {
      category,
      text,
      topicKey: effectiveTopicKey,
      jobId: effectiveJobId,
      imageCount: shots.length,
      masked,
    },
    limits,
  );

  const addFiles = useCallback((incoming: readonly File[]): void => {
    if (!incoming.length) return;
    setFileError('');
    setSubmitNotice(null);
    let count = shotsRef.current.length;
    const accepted: PendingShot[] = [];
    let firstErr = '';
    for (const file of incoming) {
      const err: string = validateFeedbackFile(file, count, limits);
      if (err) {
        if (!firstErr) firstErr = err;
        continue;
      }
      shotUidSeq += 1;
      accepted.push({
        uid: `shot-${shotUidSeq}`,
        file,
        previewUrl: URL.createObjectURL(file),
        annotated: false,
        uploaded: null,
      });
      count += 1;
    }
    if (firstErr) setFileError(firstErr);
    if (accepted.length) {
      setShots((prev) => [...prev, ...accepted]);
      // 新增未打码图片时要求重新确认勾选，避免沿用旧勾选误交未打码原图
      setMasked(false);
    }
  }, [limits]);

  const removeShot = useCallback((uid: string): void => {
    setShots((prev) => {
      const hit = prev.find((x) => x.uid === uid);
      if (hit) URL.revokeObjectURL(hit.previewUrl);
      const next = prev.filter((x) => x.uid !== uid);
      if (!next.length) setMasked(false);
      return next;
    });
    setFileError('');
  }, []);

  const handleAnnotated = useCallback((uid: string, nextFile: File): void => {
    setAnnotatingUid(null);
    const err: string = validateFeedbackFile(nextFile, 0, limits);
    if (err) {
      setFileError(err);
      return;
    }
    setFileError('');
    setShots((prev) => prev.map((s) => {
      if (s.uid !== uid) return s;
      URL.revokeObjectURL(s.previewUrl);
      return {
        ...s,
        file: nextFile,
        previewUrl: URL.createObjectURL(nextFile),
        annotated: true,
        uploaded: null,
      };
    }));
  }, [limits]);

  const handlePaste = useCallback((e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
    const items = e.clipboardData?.items;
    if (!items) return;
    const files: File[] = [];
    for (let i = 0; i < items.length; i += 1) {
      const it = items[i];
      if (it.kind === 'file' && it.type.startsWith('image/')) {
        const f = it.getAsFile();
        if (f) files.push(f);
      }
    }
    if (files.length) {
      e.preventDefault();
      addFiles(files);
    }
  }, [addFiles]);

  const handleSubmit = useCallback(async (): Promise<void> => {
    if (submitting) return;
    if (formError) {
      setSubmitNotice({ kind: 'err', text: formError });
      return;
    }
    setSubmitting(true);
    onSubmittingChange?.(true);
    setSubmitNotice(null);
    setFileError('');
    const ac = new AbortController();
    abortRef.current = ac;

    try {
      const uploadedFiles: SayFile[] = [];
      const currentShots = shotsRef.current;
      for (let i = 0; i < currentShots.length; i += 1) {
        const s = currentShots[i];
        if (s.uploaded) {
          uploadedFiles.push(s.uploaded);
          continue;
        }
        setStageText(`正在上传截图（${i + 1}/${currentShots.length}）…`);
        const done = await uploadFeedbackFile(
          s.file,
          { uploadStart, uploadPart, uploadDone },
          ac.signal,
        );
        uploadedFiles.push(done);
        // 记住已完成上传的附件，后续若发件校验失败无需重传同一张图
        setShots((prev) => prev.map((x) => (x.uid === s.uid ? { ...x, uploaded: done } : x)));
      }

      setStageText('正在提交并转给管家…');
      const opId: string = draftOpIdRef.current || (draftOpIdRef.current = newFeedbackOpId());
      const req = buildFeedbackOutboxRequest(
        opId,
        {
          category,
          text,
          topicKey: effectiveTopicKey,
          jobId: effectiveJobId,
          masked,
        },
        uploadedFiles,
      );
      const outcome = await submitFeedbackOp(
        { postOutbox, fetchOutboxStatus },
        req,
        { signal: ac.signal },
      );

      if (outcome.phase === 'done') {
        draftOpIdRef.current = '';
        if (outcome.item) {
          qc.setQueryData<FeedbackFetchResult>(FEEDBACK_KEY, (prev) => mergeFeedbackItem(prev, outcome.item!));
        }
        void qc.invalidateQueries({ queryKey: FEEDBACK_KEY });
        setDoneResult({ message: outcome.message, item: outcome.item });
        onSubmitted?.(outcome.item);
        return;
      }
      if (outcome.phase === 'failed') {
        // Covey 已终态拒收该 op_id，清空以便修改后用新号重新提交
        draftOpIdRef.current = '';
        setSubmitNotice({ kind: 'err', text: outcome.message });
        return;
      }
      if (outcome.phase === 'unsupported' || outcome.phase === 'timeout') {
        setSubmitNotice({ kind: 'warn', text: outcome.message });
        return;
      }
      setSubmitNotice({ kind: 'err', text: outcome.message });
    } catch (err: unknown) {
      if (!ac.signal.aborted) {
        const classified = classifyFeedbackError(err);
        setSubmitNotice({
          kind: classified.unsupported ? 'warn' : 'err',
          text: classified.message,
        });
      }
    } finally {
      setSubmitting(false);
      onSubmittingChange?.(false);
      setStageText('');
      if (abortRef.current === ac) abortRef.current = null;
    }
  }, [
    submitting,
    formError,
    category,
    text,
    effectiveTopicKey,
    effectiveJobId,
    masked,
    qc,
    onSubmitted,
    onSubmittingChange,
  ]);

  const handleReset = useCallback((): void => {
    draftOpIdRef.current = '';
    for (const s of shotsRef.current) URL.revokeObjectURL(s.previewUrl);
    setShots([]);
    setMasked(false);
    setText('');
    setFileError('');
    setSubmitNotice(null);
    setDoneResult(null);
  }, []);

  const annotatingShot = annotatingUid ? shots.find((s) => s.uid === annotatingUid) ?? null : null;

  if (doneResult) {
    return (
      <div className="fb-done-card" data-testid="feedback-done-card" role="status">
        <div className="fb-done-head">
          <CheckCircle2 aria-hidden="true" />
          <span>{doneResult.item ? `反馈 ${doneResult.item.id} 已收到` : '反馈已收到'}</span>
        </div>
        <p className="fb-done-msg">{doneResult.message}</p>
        <div className="fb-done-acts">
          {listAvailable && onViewList ? (
            <Button
              variant="brand"
              size="sm"
              data-testid="feedback-view-list-btn"
              onClick={() => onViewList(doneResult.item?.id)}
            >
              查看我的反馈
            </Button>
          ) : null}
          <Button variant="secondary" size="sm" data-testid="feedback-another-btn" onClick={handleReset}>
            再提一条
          </Button>
          {onClose ? (
            <Button variant="ghost" size="sm" onClick={onClose}>
              关闭
            </Button>
          ) : null}
        </div>
      </div>
    );
  }

  return (
    <form
      className="fb-form"
      data-testid="feedback-form"
      onSubmit={(e) => {
        e.preventDefault();
        void handleSubmit();
      }}
    >
      {initialTopicKey ? (
        <div className="fb-ctx" data-testid="feedback-context-bar">
          <div className="fb-ctx-info">
            <div className="fb-ctx-row">
              <span>{attachTopic ? '关联话题：' : '已取消关联话题'}</span>
              {attachTopic ? (
                <span className="fb-ctx-name" title={initialTopicLabel || initialTopicKey}>
                  {initialTopicLabel || initialTopicKey}
                  {effectiveJobId ? ` · 第 ${effectiveJobId} 轮` : ''}
                </span>
              ) : null}
            </div>
            <span className="fb-ctx-sub">
              {attachTopic
                ? '提交时自动附脱敏诊断摘要与近期步骤，不上传整份日志或密钥。'
                : '不关联话题时，请填写一句问题描述。'}
            </span>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            data-testid="feedback-toggle-topic"
            disabled={submitting}
            onClick={() => setAttachTopic((v) => !v)}
          >
            <Unlink aria-hidden="true" />
            <span>{attachTopic ? '不关联' : '重新关联'}</span>
          </Button>
        </div>
      ) : null}

      <div className="fb-field">
        <div className="fb-label-row">
          <span className="fb-label" id="fb-cat-label">问题分类</span>
        </div>
        <div className="fb-cats" role="radiogroup" aria-labelledby="fb-cat-label">
          {categories.map((c) => {
            const active: boolean = category === c.key;
            return (
              <button
                key={c.key}
                type="button"
                role="radio"
                aria-checked={active}
                data-testid={`feedback-cat-${c.key}`}
                className={`fb-cat-btn${active ? ' on' : ''}`}
                disabled={submitting}
                onClick={() => {
                  setCategory(c.key);
                  setSubmitNotice(null);
                }}
              >
                {c.words}
              </button>
            );
          })}
        </div>
      </div>

      <div className="fb-field">
        <div className="fb-label-row">
          <label className="fb-label" htmlFor="fb-desc-input">
            问题描述
            <span className="fb-label-hint">
              {effectiveTopicKey ? '（选填，已附本话题诊断）' : '（必填）'}
            </span>
          </label>
          <span className={`fb-cnt short${overLimit ? ' over' : ''}`} data-testid="feedback-char-count">
            {charCount} / {limits.text}
          </span>
        </div>
        <textarea
          id="fb-desc-input"
          className={`fb-textarea${overLimit ? ' invalid' : ''}`}
          data-testid="feedback-textarea"
          value={text}
          disabled={submitting}
          placeholder={effectiveTopicKey
            ? '补充一下刚才做了什么、预期结果是什么（可直接提交，也支持粘贴截图）'
            : '说一下遇到了什么问题、在哪一步卡住或有什么建议（支持粘贴截图）'}
          onChange={(e) => {
            setText(e.target.value);
            setSubmitNotice(null);
          }}
          onPaste={handlePaste}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
              e.preventDefault();
              void handleSubmit();
            }
          }}
        />
      </div>

      <div className="fb-field">
        <div className="fb-label-row">
          <span className="fb-label">截图（选填）</span>
          <span className="fb-cnt short" data-testid="feedback-img-count">
            {shots.length} / {limits.images}
          </span>
        </div>
        <div className="fb-upload-bar">
          <input
            ref={fileInputRef}
            type="file"
            className="fb-file-input"
            data-testid="feedback-file-input"
            accept={limits.image_mimes.join(',')}
            multiple
            onChange={(e) => {
              const list = e.target.files ? Array.from(e.target.files) : [];
              e.target.value = '';
              addFiles(list);
            }}
          />
          <Button
            type="button"
            variant="secondary"
            size="sm"
            data-testid="feedback-add-image"
            disabled={submitting || shots.length >= limits.images}
            onClick={() => fileInputRef.current?.click()}
          >
            <ImagePlus aria-hidden="true" />
            <span>添加截图</span>
          </Button>
          <span className="fb-label-hint">
            PNG / JPEG / WebP，单张 ≤ {Math.round(limits.image_bytes / 1024 / 1024)} MB，带图须先手工涂抹打码
          </span>
        </div>

        {fileError ? (
          <div className="fb-notice is-err" role="alert" data-testid="feedback-file-error">
            <AlertCircle aria-hidden="true" />
            <span className="fb-notice-tx">{fileError}</span>
          </div>
        ) : null}

        {shots.length > 0 ? (
          <div className="fb-img-list" data-testid="feedback-shot-list">
            {shots.map((s) => (
              <div key={s.uid} className="fb-img-card" data-testid="feedback-shot-card">
                <button
                  type="button"
                  className="fb-img-thumb-btn"
                  disabled={submitting}
                  aria-label={`打开打码标注：${s.file.name}`}
                  onClick={() => setAnnotatingUid(s.uid)}
                >
                  <img className="fb-img-thumb" src={s.previewUrl} alt={s.file.name} />
                  <span className={`fb-img-tag short${s.annotated ? ' done' : ''}`}>
                    {s.annotated ? '已打码标注' : '点此打码'}
                  </span>
                </button>
                <div className="fb-img-meta">
                  <span className="fb-img-name" title={s.file.name}>{s.file.name}</span>
                  <span className="fb-img-size">{formatFeedbackBytes(s.file.size)}</span>
                  <div className="fb-img-acts">
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      data-testid="feedback-annotate-btn"
                      disabled={submitting}
                      onClick={() => setAnnotatingUid(s.uid)}
                    >
                      <Paintbrush aria-hidden="true" />
                      <span>打码</span>
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      aria-label={`移除截图 ${s.file.name}`}
                      data-testid="feedback-remove-shot"
                      disabled={submitting}
                      onClick={() => removeShot(s.uid)}
                    >
                      <Trash2 aria-hidden="true" />
                    </Button>
                  </div>
                </div>
              </div>
            ))}
          </div>
        ) : null}

        {shots.length > 0 ? (
          <label className={`fb-mask-box${masked ? ' checked' : ''}`} data-testid="feedback-mask-label">
            <input
              type="checkbox"
              className="fb-mask-check"
              data-testid="feedback-mask-checkbox"
              checked={masked}
              disabled={submitting}
              onChange={(e) => {
                setMasked(e.target.checked);
                setSubmitNotice(null);
              }}
            />
            <span className="fb-mask-tx">
              <span className="fb-mask-title">已涂掉密钥与账号</span>
              <span className="fb-mask-sub">
                截图仅存在本机用于排查，系统不会自动打码；请确认已在标注里用马赛克或画笔涂掉密钥、令牌与账号信息。
              </span>
            </span>
          </label>
        ) : null}
      </div>

      {submitNotice ? (
        <div
          className={`fb-notice ${submitNotice.kind === 'warn' ? 'is-warn' : 'is-err'}`}
          role="alert"
          data-testid="feedback-submit-notice"
        >
          {submitNotice.kind === 'warn' ? <Info aria-hidden="true" /> : <AlertCircle aria-hidden="true" />}
          <span className="fb-notice-tx">{submitNotice.text}</span>
        </div>
      ) : null}

      <div className="fb-foot">
        <span className="fb-foot-note" role="status">
          {stageText ? (
            stageText
          ) : shots.length > 0 && !masked ? (
            '请先勾选“已涂掉密钥与账号”'
          ) : (
            <span className="fb-foot-kbd">⌘/Ctrl + Enter 提交</span>
          )}
        </span>
        <div className="fb-foot-acts">
          {onClose ? (
            <Button type="button" variant="secondary" size="sm" disabled={submitting} onClick={onClose}>
              取消
            </Button>
          ) : null}
          <Button
            type="submit"
            variant="brand"
            size="sm"
            data-testid="feedback-submit-btn"
            disabled={submitting || Boolean(formError)}
          >
            {submitting ? '提交中…' : '提交反馈'}
          </Button>
        </div>
      </div>

      {annotatingShot ? (
        <ErrorBoundary
          fallback={null}
          onError={() => setAnnotatingUid(null)}
        >
          <Suspense fallback={null}>
            <LazyImageAnnotator
              imageUrl={annotatingShot.previewUrl}
              filename={annotatingShot.file.name}
              initialTool="mosaic"
              maxBytes={limits.image_bytes}
              onConfirm={(nextFile) => handleAnnotated(annotatingShot.uid, nextFile)}
              onCancel={() => setAnnotatingUid(null)}
            />
          </Suspense>
        </ErrorBoundary>
      ) : null}
    </form>
  );
};
