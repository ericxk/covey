'use strict';

/**
 * 视图层防绕过统一选择器静态规则（供 eslint.config.js 与单测共用）：
 * 拦住 11 个视图层文件直接读取话题原料字段（.unseen / .board / .latest_status）、
 * 直接拿 .state / .status 比对中文或底层枚举，或直接引入已由选择器接管的底层状态/额度函数。
 */

const GUARDED_VIEW_FILES = [
  'client/src/cv/Board.tsx',
  'client/src/cv/BoardRail.tsx',
  'client/src/cv/Sidebar.tsx',
  'client/src/cv/sideGroupTopics.ts',
  'client/src/cv/ProjectsPage.tsx',
  'client/src/cv/topicsList.ts',
  'client/src/cv/quickSwitch.ts',
  'client/src/cv/Search.tsx',
  'client/src/cv/briefData.ts',
  'client/src/cv/railData.ts',
  'client/src/cv/reportData.ts',
];

const FORBIDDEN_IMPORTS = {
  lib: new Set(['toneOf', 'isRunning', 'isWaiting', 'isRunningTone', 'isFinished', 'isRunningTurn']),
  topicText: new Set(['listTone']),
  quota: new Set(['capsuleOf']),
};

const FORBIDDEN_RAW_PROPS = new Set(['unseen', 'board', 'latest_status']);

const RAW_STATE_AND_STATUS_LITERALS = new Set([
  '在做', '等你', '做完', '已停止', '停住了', '停住', '失败', '可能卡住', '空闲', '排队', '收起', '已取消', '有结果',
  'running', 'queued', 'waiting', 'waiting_user', 'waiting_workspace',
  'failed', 'interrupted', 'stopped', 'cancelled', 'stuck',
  'open', 'held', 'answered', 'closed', 'pending',
]);

const RAW_STATUS_ONLY_LITERALS = new Set(['done']);

const COMPARE_OPS = new Set(['===', '!==', '==', '!=']);

function staticPropName(node) {
  if (!node || node.type !== 'MemberExpression') return null;
  if (!node.computed && node.property.type === 'Identifier') return node.property.name;
  if (node.computed && node.property.type === 'Literal' && typeof node.property.value === 'string') {
    return node.property.value;
  }
  return null;
}

function unwrapChain(node) {
  return node && node.type === 'ChainExpression' ? node.expression : node;
}

function stringLiteralValue(node) {
  if (!node) return null;
  if (node.type === 'Literal' && typeof node.value === 'string') return node.value;
  if (node.type === 'TemplateLiteral' && node.expressions.length === 0 && node.quasis.length === 1) {
    return node.quasis[0].value.cooked ?? node.quasis[0].value.raw;
  }
  return null;
}

function isForbiddenLiteralForProp(prop, lit) {
  if (RAW_STATE_AND_STATUS_LITERALS.has(lit)) return true;
  return prop === 'status' && RAW_STATUS_ONLY_LITERALS.has(lit);
}

function extractStringElements(node) {
  const out = [];
  if (!node) return out;
  if (node.type === 'ArrayExpression') {
    for (const el of node.elements) {
      const s = stringLiteralValue(el);
      if (s !== null) out.push(s);
    }
    return out;
  }
  if (
    node.type === 'NewExpression'
    && node.callee.type === 'Identifier'
    && node.callee.name === 'Set'
    && node.arguments.length >= 1
  ) {
    return extractStringElements(node.arguments[0]);
  }
  return out;
}

function sourceTail(source) {
  const clean = String(source || '').replace(/\\/g, '/').replace(/\.(t|j)sx?$/u, '');
  const parts = clean.split('/');
  return parts[parts.length - 1] || '';
}

const noRawViewStateRule = {
  meta: {
    type: 'problem',
    docs: {
      description: '禁止视图层文件绕过 topicSelectors / quotaSelectors 直接比较原料状态、未读或看板字段',
    },
    schema: [],
    messages: {
      rawProp: '视图层禁止直接读取原料字段 `.{{prop}}`，请改用 topicSelectors.ts 统一选择器。',
      rawCompare: '视图层禁止直接拿 `.{{prop}}` 比较原料状态值 "{{value}}"，请改用 topicSelectors.ts 统一选择器。',
      rawImport: '视图层禁止从 {{source}} 直接引入 `{{name}}`，请改用 {{suggest}}。',
    },
  },
  create(context) {
    return {
      ImportDeclaration(node) {
        const tail = sourceTail(node.source.value);
        const banned = FORBIDDEN_IMPORTS[tail];
        if (!banned) return;
        const suggest = tail === 'quota' ? './quotaSelectors' : './topicSelectors';
        for (const spec of node.specifiers) {
          if (spec.type !== 'ImportSpecifier') continue;
          const imported = spec.imported.type === 'Identifier' ? spec.imported.name : spec.imported.value;
          if (banned.has(imported)) {
            context.report({
              node: spec,
              messageId: 'rawImport',
              data: { source: node.source.value, name: imported, suggest },
            });
          }
        }
      },
      MemberExpression(node) {
        const prop = staticPropName(node);
        if (prop && FORBIDDEN_RAW_PROPS.has(prop)) {
          context.report({
            node: node.property,
            messageId: 'rawProp',
            data: { prop },
          });
        }
      },
      BinaryExpression(node) {
        if (!COMPARE_OPS.has(node.operator)) return;
        const left = unwrapChain(node.left);
        const right = unwrapChain(node.right);
        const pairs = [
          [staticPropName(left), stringLiteralValue(right)],
          [staticPropName(right), stringLiteralValue(left)],
        ];
        for (const [prop, lit] of pairs) {
          if ((prop === 'state' || prop === 'status') && lit !== null && isForbiddenLiteralForProp(prop, lit)) {
            context.report({
              node,
              messageId: 'rawCompare',
              data: { prop, value: lit },
            });
          }
        }
      },
      CallExpression(node) {
        const callee = unwrapChain(node.callee);
        const method = staticPropName(callee);
        if ((method !== 'includes' && method !== 'has') || node.arguments.length === 0) return;
        const arg = unwrapChain(node.arguments[0]);
        const prop = staticPropName(arg);
        if (prop !== 'state' && prop !== 'status') return;
        const items = extractStringElements(callee.object);
        const hit = items.find((s) => isForbiddenLiteralForProp(prop, s));
        if (hit !== undefined) {
          context.report({
            node,
            messageId: 'rawCompare',
            data: { prop, value: hit },
          });
        }
      },
      SwitchStatement(node) {
        const prop = staticPropName(unwrapChain(node.discriminant));
        if (prop !== 'state' && prop !== 'status') return;
        for (const sc of node.cases) {
          const lit = stringLiteralValue(sc.test);
          if (lit !== null && isForbiddenLiteralForProp(prop, lit)) {
            context.report({
              node: sc,
              messageId: 'rawCompare',
              data: { prop, value: lit },
            });
          }
        }
      },
    };
  },
};

const coveyViewPlugin = {
  rules: {
    'no-raw-view-state': noRawViewStateRule,
  },
};

module.exports = {
  GUARDED_VIEW_FILES,
  coveyViewPlugin,
  noRawViewStateRule,
};
