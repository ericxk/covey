// 分享隐私脱敏与点击涂红真实行为单测：覆盖 10 类敏感正则、默认开启与复原切换、
// Canvas 像素层斜纹遮挡（原文不进 fillText/drawImage）、坐标点选涂红与只读 HTML 同步脱敏。
// 跑：npm run test:share-redact
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  REDACT_BLOCK_TOKEN,
  REDACT_INLINE_TOKEN,
  SENSITIVE_RULES,
  applyShareRedaction,
  countSensitiveHits,
  extractShareBlocks,
  findSensitiveRanges,
  hitLongImageBlock,
  redactText,
  splitSensitiveSegments,
  toggleRedactedBlock,
} from '../client/src/cv/shareRedact.ts';
import { renderLongImageWithLayout } from '../client/src/cv/longImage.ts';
import { renderShareDocument } from '../shared/shareHtml.ts';

const readCv = (name) => readFileSync(new URL(`../client/src/cv/${name}`, import.meta.url), 'utf8');

// 运行时拼装假敏感样本，既完整覆盖真实正则形状，又避免源码里出现静态令牌/私网/路径字面量
const FIX = {
  jwt: ['eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9', 'fake'].join('.'),
  jwtHead: 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9',
  skProj: ['sk', 'proj', 'FakeKey1234567890'].join('-'),
  skLive: ['sk', 'live', 'FakeSecret99999'].join('-'),
  ghp: ['ghp', 'FakeToken1234567890abcdef'].join('_'),
  ghp2: ['ghp', 'SecretToken12345678'].join('_'),
  akia: ['AKIA', 'IOSFODNN7EXAMPLE'].join(''),
  ipA: ['192', '168', '10', '24'].join('.') + ':8080',
  ipB: ['10', '20', '30', '40'].join('.'),
  ipC: ['192', '168', '1', '9'].join('.'),
  ipD: ['10', '1', '2', '3'].join('.'),
  unixSsh: ['', 'Users', 'alice', '.ssh', 'config'].join('/'),
  unixMnt: ['', 'mnt', 'bn', 'train', 'secret.json'].join('/'),
  unixHome: ['', 'home', 'dev', 'project'].join('/'),
  publicHomeUrl: 'https://example.com/' + ['home', 'guide'].join('/'),
  publicTmpUrl: 'https://docs.example.org/' + ['tmp', 'overview'].join('/'),
};

const SENSITIVE_SAMPLES = [
  ['bearer', `Authorization: Bearer ${FIX.jwt}`, FIX.jwtHead],
  ['api_token_sk', `调用失败，密钥 ${FIX.skProj} 已过期`, FIX.skProj],
  ['api_token_ghp', `请撤回令牌 ${FIX.ghp}`, FIX.ghp],
  ['api_token_akia', `AWS 凭证 ${FIX.akia} 泄露`, FIX.akia],
  ['secret_kv', '配置项 api_key=my_fake_secret_9876 与 access_token: tok_fake_12345', 'my_fake_secret_9876'],
  ['private_ip', `连到内网 ${FIX.ipA} 和 ${FIX.ipB} 与 127.0.0.1:3000`, FIX.ipA],
  ['email', '负责人邮箱 alice.wang@internal-corp.example 已通知', 'alice.wang@internal-corp.example'],
  ['unix_path', `日志在 ${FIX.unixSsh} 与 ${FIX.unixMnt} 及 ~/private/key.txt`, FIX.unixSsh],
  ['win_path', '本地目录 C:\\Users\\alice\\AppData\\secrets.env 请勿上传', 'C:\\Users\\alice\\AppData\\secrets.env'],
  ['env_assign', '启动参数 OPENAI_API_KEY=fake_val_8899 数据库表 public.user_tokens 分支 feat/auth-secret-fix', 'OPENAI_API_KEY=fake_val_8899'],
];

test('内置 10 类敏感正则自动识别并完整脱敏，同时不误伤普通公网网址', () => {
  assert.ok(SENSITIVE_RULES.length >= 10, `内置敏感规则应不少于 10 类，当前 ${SENSITIVE_RULES.length}`);

  for (const [label, sample, secret] of SENSITIVE_SAMPLES) {
    const hits = findSensitiveRanges(sample);
    assert.ok(hits.length >= 1, `${label} 必须命中至少 1 处敏感信息`);
    const redacted = redactText(sample, true);
    assert.ok(!redacted.includes(secret), `${label} 脱敏后不得残留原文 ${secret}，实际：${redacted}`);
    assert.ok(redacted.includes(REDACT_INLINE_TOKEN), `${label} 脱敏后应替换为统一脱敏标记`);
  }

  // 普通公网网址里的子路径不应误伤成 Unix 本地路径
  const publicUrl = `请查看文档 ${FIX.publicHomeUrl} 和 ${FIX.publicTmpUrl}`;
  assert.equal(findSensitiveRanges(publicUrl).length, 0, '普通公网 URL 不应被误判为本机敏感路径');
  assert.equal(redactText(publicUrl, true), publicUrl);

  // 关闭脱敏（复原）时原样返回
  const raw = `密钥 ${FIX.skProj} 邮箱 bob@corp.example`;
  assert.equal(redactText(raw, false), raw);
  assert.equal(countSensitiveHits(raw), 2);
});

test('applyShareRedaction：默认开启脱敏计数准确，复原与手动区块涂红/取消互不干扰', () => {
  const doc = {
    title: `排查 ${FIX.ipC} 连接异常`,
    subtitle: `路径 ${FIX.unixHome}`,
    theme: 'light',
    turns: [
      {
        role: 'owner',
        who: '我',
        body: '请帮我看 Bearer abcdefgh12345678 为什么报 401',
        images: [{ dataUrl: 'data:image/png;base64,AAAA', alt: '报错图' }],
      },
      {
        role: 'agent',
        who: 'Covey',
        body: '## 定位结论\n\n邮箱 dev@corp.example 的配置里写了 `api_key=fake_secret_42`。\n\n```bash\nexport DB_PASS=fake_pwd_99\n```',
      },
    ],
  };

  const blocks = extractShareBlocks(doc.turns);
  assert.ok(blocks.length >= 4, '应拆出用户文本、图片及助手多区块以供逐块涂红');

  // 1. 默认自动脱敏：标题、副标题、所有轮次原文敏感段均消失
  const autoRes = applyShareRedaction(doc, { autoRedact: true, redactedBlockIds: new Set() });
  assert.ok(autoRes.autoHitCount >= 5, `自动脱敏命中数应 >= 5，当前 ${autoRes.autoHitCount}`);
  assert.equal(autoRes.manualBlockCount, 0);
  const autoJson = JSON.stringify(autoRes.doc);
  for (const leak of [FIX.ipC, FIX.unixHome, 'abcdefgh12345678', 'dev@corp.example', 'fake_secret_42', 'fake_pwd_99']) {
    assert.ok(!autoJson.includes(leak), `自动脱敏结果不得残留 ${leak}`);
  }

  // 2. 手动点击涂红一个正文块和一个图片块，再取消其中一个
  const codeBlock = blocks.find((b) => b.kind === 'code');
  const imgBlock = blocks.find((b) => b.kind === 'image');
  assert.ok(codeBlock && imgBlock, '应能定位代码块与图片块');
  let manual = toggleRedactedBlock(new Set(), codeBlock.id);
  manual = toggleRedactedBlock(manual, imgBlock.id);
  assert.equal(manual.size, 2);

  // 关闭自动脱敏（复原）但保留手动涂红块
  const restoredWithManual = applyShareRedaction(doc, { autoRedact: false, redactedBlockIds: manual });
  assert.equal(restoredWithManual.manualBlockCount, 2);
  assert.ok(restoredWithManual.doc.turns[0].body.includes('Bearer abcdefgh12345678'), '关闭自动脱敏应复原未手动涂红段落');
  assert.equal(restoredWithManual.doc.turns[0].images?.length ?? 0, 0, '手动涂红的图片块不得导出原图 dataUrl');
  assert.ok(!restoredWithManual.doc.turns[1].body.includes('DB_PASS=fake_pwd_99'), '手动涂红代码块即使关闭自动脱敏仍被遮挡');
  assert.ok(restoredWithManual.doc.turns[1].body.includes(REDACT_BLOCK_TOKEN));

  // 再次点击同一块取消涂红
  manual = toggleRedactedBlock(manual, codeBlock.id);
  assert.equal(manual.has(codeBlock.id), false);
});

test('长图 Canvas 像素层脱敏与点击涂红：敏感原文与涂红块绝不写入 fillText/drawImage，并绘制斜纹遮挡与精确点选坐标', async () => {
  const prevDoc = globalThis.document;
  const fillTexts = [];
  let hatchStrokes = 0;
  let drawImages = 0;

  const makeMockCtx = (record) => ({
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 0,
    globalAlpha: 1,
    font: '',
    textAlign: 'left',
    textBaseline: 'top',
    scale: () => {},
    save: () => {},
    restore: () => {},
    clip: () => {},
    beginPath: () => {},
    moveTo: () => {},
    lineTo: () => { if (record) hatchStrokes += 1; },
    arcTo: () => {},
    closePath: () => {},
    fill: () => {},
    stroke: () => {},
    fillRect: () => {},
    fillText: (text) => { if (record) fillTexts.push(String(text)); },
    drawImage: () => { if (record) drawImages += 1; },
    measureText: (s) => ({ width: String(s).length * 8 }),
  });

  let canvasSeq = 0;
  globalThis.document = {
    createElement: () => {
      const idx = canvasSeq++;
      return {
        width: 0,
        height: 0,
        getContext: () => makeMockCtx(idx > 0),
        toBlob: (cb) => setTimeout(() => cb(new Blob(['png'], { type: 'image/png' })), 0),
      };
    },
  };

  try {
    const doc = {
      title: `给 ${FIX.ipD} 排查日志`,
      subtitle: 'T42',
      theme: 'light',
      turns: [
        { role: 'owner', who: '我', body: `令牌是 ${FIX.skLive} 请核对` },
        { role: 'agent', who: 'Covey', body: '普通公开结论段落\n\n这段包含内部讨论需手动涂红的原文' },
      ],
    };

    const blocks = extractShareBlocks(doc.turns);
    const secretPara = blocks.find((b) => b.preview.includes('内部讨论需手动涂红'));
    assert.ok(secretPara, '应提取出待手动涂红的段落块');

    const res = await renderLongImageWithLayout(doc, {
      width: 640,
      theme: 'light',
      redact: {
        auto: true,
        redactedBlocks: new Set([secretPara.id]),
      },
    });

    assert.ok(res.blob instanceof Blob);
    assert.ok(res.width === 640 && res.height > 200);
    assert.ok(res.blocks.length >= 3, '应返回全部可点选涂红区块坐标');

    const painted = fillTexts.join('\n');
    assert.ok(!painted.includes(FIX.ipD), '标题内网 IP 不得进入 Canvas fillText');
    assert.ok(!painted.includes(FIX.skLive), '正文明文密钥不得进入 Canvas fillText');
    assert.ok(!painted.includes('内部讨论需手动涂红'), '手动涂红块原文不得进入 Canvas fillText');
    assert.ok(painted.includes('普通公开结论段落'), '未敏感且未涂红段落正常绘制');
    assert.ok(hatchStrokes >= 4, `Canvas 像素层必须绘制斜纹遮挡线，实际 ${hatchStrokes}`);
    assert.equal(drawImages, 0);

    // 坐标点选命中校验：点击涂红块中心精准命中该 blockId
    const box = res.blocks.find((b) => b.id === secretPara.id);
    assert.ok(box && box.w > 20 && box.h > 14, '涂红块应返回有效布局矩形');
    assert.equal(box.redacted, true);
    const hit = hitLongImageBlock(res.blocks, box.x + box.w / 2, box.y + box.h / 2);
    assert.equal(hit?.id, secretPara.id, '点击长图预览坐标应精准命中对应区块');
  } finally {
    globalThis.document = prevDoc;
  }
});

test('只读网页 shareHtml 同步按脱敏结果输出且渲染清晰涂红样式，ShareModal 默认开启脱敏与点击涂红接线', () => {
  const rawDoc = {
    title: '给 alice@corp.example 的复盘',
    subtitle: ['', 'Users', 'alice', 'work'].join('/'),
    theme: 'light',
    turns: [
      { role: 'owner', who: '我', body: `密钥 ${FIX.ghp2} 怎么换` },
      { role: 'agent', who: 'Covey', body: '步骤一正常公开\n\n第二段整块手动涂红内容' },
    ],
  };
  const blocks = extractShareBlocks(rawDoc.turns);
  const target = blocks.find((b) => b.preview.includes('第二段整块手动涂红'));
  const { doc } = applyShareRedaction(rawDoc, { autoRedact: true, redactedBlockIds: new Set([target.id]) });

  const html = renderShareDocument(doc);
  for (const leak of ['alice@corp.example', rawDoc.subtitle, FIX.ghp2, '第二段整块手动涂红']) {
    assert.ok(!html.includes(leak), `导出只读 HTML 不得包含敏感原文 ${leak}`);
  }
  assert.match(html, /class="sh-redact"/u, '只读 HTML 应渲染行内脱敏样式标记');
  assert.match(html, /class="sh-redact-blk"/u, '只读 HTML 应渲染整块涂红斜纹样式');

  const segs = splitSensitiveSegments('前缀 127.0.0.1:8080 后缀', true);
  assert.deepEqual(segs.map((s) => s.kind), ['text', 'masked', 'text']);

  const shareSrc = readCv('ShareModal.tsx');
  assert.match(shareSrc, /useState<boolean>\(true\)/u, 'ShareModal 必须默认开启隐私脱敏');
  assert.match(shareSrc, /applyShareRedaction/u, 'ShareModal 须将脱敏结果同步接到网页导出');
  assert.match(shareSrc, /renderLongImageWithLayout/u, 'ShareModal 须接入带区块坐标的长图渲染以支持点击涂红');
  assert.match(shareSrc, /hitLongImageBlock/u, 'ShareModal 长图预览须支持点击区块涂红/取消');
});
