// Covey 2.0 React 组件挂载测试用的轻量化 JSDOM 初始化，仅在当前测试进程生效。
import { JSDOM } from 'jsdom';

export const testDom = new JSDOM('<!doctype html><html><body></body></html>', {
  url: 'http://localhost/topics/tA',
});

Object.assign(globalThis, {
  window: testDom.window,
  document: testDom.window.document,
});
Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  value: testDom.window.navigator,
});
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

for (const key of [
  'Element',
  'HTMLElement',
  'HTMLTextAreaElement',
  'HTMLInputElement',
  'HTMLButtonElement',
  'SVGElement',
  'Node',
  'Document',
  'DocumentFragment',
  'MutationObserver',
  'ResizeObserver',
  'getComputedStyle',
  'CustomEvent',
  'Event',
  'InputEvent',
  'FocusEvent',
  'KeyboardEvent',
  'MouseEvent',
  'PointerEvent',
  'DOMRect',
  'AbortController',
  'AbortSignal',
]) {
  if (!(key in globalThis) && testDom.window[key]) {
    globalThis[key] = testDom.window[key];
  }
}

if (!globalThis.ResizeObserver) {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}

window.matchMedia = (query) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent() {
    return false;
  },
});

window.requestAnimationFrame = (cb) => window.setTimeout(cb, 0);
window.cancelAnimationFrame = (id) => window.clearTimeout(id);
window.HTMLElement.prototype.scrollIntoView = () => {};
window.HTMLElement.prototype.setPointerCapture = () => {};
window.HTMLElement.prototype.releasePointerCapture = () => {};
window.HTMLElement.prototype.hasPointerCapture = () => false;
globalThis.requestAnimationFrame = window.requestAnimationFrame;
globalThis.cancelAnimationFrame = window.cancelAnimationFrame;
