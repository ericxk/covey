// 插件组件单测：JSDOM 只在本进程；Vite 加载真实组件，测试入口替换网络与无关重组件。
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/settings/plugins/demo' });
Object.assign(globalThis, { window: dom.window, document: dom.window.document });
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: dom.window.navigator });
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
for (const key of ['Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'DocumentFragment', 'ShadowRoot', 'MutationObserver', 'ResizeObserver', 'getComputedStyle', 'CustomEvent', 'Event', 'FocusEvent', 'KeyboardEvent', 'MouseEvent', 'PointerEvent', 'DOMRect', 'HTMLIFrameElement']) {
  if (!(key in globalThis) && dom.window[key]) globalThis[key] = dom.window[key];
}
if (!globalThis.ResizeObserver) globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
window.matchMedia = (query) => ({
  matches: !query.includes('min-width'), media: query, onchange: null,
  addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {}, dispatchEvent() { return false; },
});
window.requestAnimationFrame = (cb) => window.setTimeout(cb, 0);
window.cancelAnimationFrame = (id) => window.clearTimeout(id);
window.HTMLElement.prototype.scrollIntoView = () => {};
window.HTMLElement.prototype.setPointerCapture = () => {};
window.HTMLElement.prototype.releasePointerCapture = () => {};
window.HTMLElement.prototype.hasPointerCapture = () => false;
globalThis.requestAnimationFrame = window.requestAnimationFrame;
globalThis.cancelAnimationFrame = window.cancelAnimationFrame;
