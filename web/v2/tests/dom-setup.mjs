// 在导入 react / @testing-library/react 之前初始化 JSDOM，确保 React 输入事件与 DOM 钩子正常注册。
import { JSDOM } from 'jsdom';

export const testDom = new JSDOM('<!doctype html><html><body></body></html>', {
  url: 'http://localhost/',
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
  'SVGElement',
  'Node',
  'Document',
  'DocumentFragment',
  'Event',
  'InputEvent',
  'MouseEvent',
  'KeyboardEvent',
  'FocusEvent',
  'CustomEvent',
  'HTMLInputElement',
  'HTMLTextAreaElement',
  'HTMLButtonElement',
  'MutationObserver',
  'getComputedStyle',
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

if (!testDom.window.matchMedia) {
  testDom.window.matchMedia = () => ({
    matches: false,
    media: '',
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {
      return false;
    },
  });
}
