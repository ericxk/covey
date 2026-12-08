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
  imageBlockId,
  redactMarkdownText,
  redactText,
  splitSensitiveSegments,
  toggleRedactedBlock,
  toggleRestoredHit,
} from '../client/src/cv/shareRedact.ts';
import { renderLongImageWithLayout } from '../client/src/cv/longImage.ts';
import { roundsToShareTurns, shareDocMarkdown, shareTurnsOf } from '../client/src/cv/shareFormat.ts';
import { idsKey, idsOf } from '../client/src/cv/sharePreview.ts';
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
  assert.match(shareSrc, /toggleRestoredHit/u, 'ShareModal 须支持单条误伤还原');
});

test('脱敏规则补齐与误伤消除：19 类敏感特征全拦截，常见研发字面量零误伤', () => {
  // 动态拼装测试样本，避免仓库静态字面量触发隐私检查，且不使用任何内部域名词
  const dyn = {
    phone: ['138', '1234', '5678'].join(''),
    idCard: ['110101', '19900307', '1234'].join(''),
    ou: ['ou', '7d8a6e6d3c3b2a1f0e9d8c7b6a5f4e3d'].join('_'),
    oc: ['oc', 'a0553eda9014c201e6969b478895c230'].join('_'),
    jwtFull: ['eyJhbGciOiJIUzI1NiJ9', 'eyJzdWIiOiIxMjM0NTY3ODkwIn0', 'dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U'].join('.'),
    ghPat: ['github', 'pat', '11ABCDEFG0123456789', 'abcdefghijklmnopqrstuvwxyz'].join('_'),
    glPat: ['glpat', 'AbCdEfGhIjKlMnOpQrSt'].join('-'),
    basic: ['dXNlcjpw', 'YXNzd29yZA=='].join(''),
    cookie: 'Cookie: sessionid=' + ['9f8e7d6c5b4a', '3210fedcba98'].join(''),
    pem: '-----BEGIN OPENSSH PRIVATE KEY-----\n' + ['b3BlbnNzaC1rZXktdjE', 'AAAAABG5vbmUAAAAEbm9uZQ'].join(''),
    rootPath: ['', 'root', '.ssh', 'id_rsa'].join('/'),
    wsPath: ['', 'workspace', 'secret', 'config.yaml'].join('/'),
    internalUrl: 'https://grafana.internal.corp.example/d/abc',
    queryToken: 'https://api.example.com/x?access_token=Zx81LmQ0aB&page=2',
    lowerEnv: 'export ' + ['openai', 'api', 'key'].join('_') + '=' + ['sk', 'live', 'abc12345'].join('_'),
    awsSecret: 'aws_secret_access_key = ' + ['wJalrXUtnFEMI', 'K7MDENG', 'bPxRfiCYEXAMPLEKEY'].join('/'),
    slackHook: ['https://hooks.slack.com', 'services', 'T000', 'B000', 'XXXXXXXXXXXXXXXX'].join('/'),
    zhPwd: '密码：Hunter2Secret',
    appSecret: 'app_secret: Qx9fK2mZpL8vT3wR',
  };

  const mustRedact = [
    ['手机号', `联系 ${dyn.phone}`, dyn.phone],
    ['身份证号', `证件 ${dyn.idCard}`, dyn.idCard],
    ['飞书 open_id', `用户 ${dyn.ou}`, dyn.ou],
    ['飞书 chat_id', `群 ${dyn.oc}`, dyn.oc],
    ['JWT', `令牌 ${dyn.jwtFull}`, 'dozjgNryP4J3jVmNHl0w5N'],
    ['app_secret', dyn.appSecret, 'Qx9fK2mZpL8vT3wR'],
    ['GitHub fine-grained', `token ${dyn.ghPat}`, dyn.ghPat],
    ['GitLab 令牌', `token ${dyn.glPat}`, dyn.glPat],
    ['Basic 认证头', `Authorization: Basic ${dyn.basic}`, dyn.basic],
    ['Cookie 会话', dyn.cookie, '9f8e7d6c5b4a'],
    ['PEM 私钥', dyn.pem, 'OPENSSH PRIVATE KEY'],
    ['/root 路径', `在 ${dyn.rootPath}`, dyn.rootPath],
    ['/workspace 路径', `在 ${dyn.wsPath}`, dyn.wsPath],
    ['内网域名', `打开 ${dyn.internalUrl}`, 'grafana.internal.corp.example'],
    ['URL 查询 access_token', dyn.queryToken, 'Zx81LmQ0aB'],
    ['小写 *_api_key=', dyn.lowerEnv, 'sk_live_abc12345'],
    ['AWS secret', dyn.awsSecret, 'bPxRfiCYEXAMPLEKEY'],
    ['Slack webhook', `告警发到 ${dyn.slackHook}`, 'XXXXXXXXXXXXXXXX'],
    ['中文密码', dyn.zhPwd, 'Hunter2Secret'],
  ];

  for (const [name, sample, secret] of mustRedact) {
    const out = redactText(sample, true);
    assert.ok(!out.includes(secret), `${name} 应脱敏且不残留 ${secret}，实际：${out}`);
    assert.ok(out.includes(REDACT_INLINE_TOKEN), `${name} 应包含脱敏标记`);
  }
  // URL 查询里非敏感后续参数保留
  assert.ok(redactText(dyn.queryToken, true).includes('&page=2'), 'URL 查询脱敏不应误吞后续无害参数');
  // 中文全角标点断句边界：口令/Cookie/环境变量/内网地址后面紧跟中文逗号或括号不得吞掉后文
  const zhPunctCases = [
    ['配置里 password: hunter2secret，同时保留 NODE_ENV=production', 'hunter2secret', '，同时保留 NODE_ENV=production', false],
    ['配置里 **password**: hunter2secret，同时保留 NODE_ENV=production', 'hunter2secret', '，同时保留 NODE_ENV=production', true],
    ['Cookie: sid=9f8e7d6c5b4a，请排查', '9f8e7d6c5b4a', '，请排查', false],
    ['密码：Hunter2Secret（临时）', 'Hunter2Secret', '（临时）', false],
    ['见 https://grafana.internal.corp.example/d/abc，详情如下', 'grafana.internal.corp.example', '，详情如下', false],
  ];
  for (const [sample, secret, tail, isMd] of zhPunctCases) {
    const out = isMd ? redactMarkdownText(sample, true) : redactText(sample, true);
    assert.ok(!out.includes(secret), `应脱敏 ${secret}：${out}`);
    assert.ok(out.includes(tail), `不应误吞中文标点后的正常正文 ${tail}：${out}`);
  }

  const mustKeep = [
    ['NODE_ENV', '启动前设 NODE_ENV=production'],
    ['DEBUG 开关', 'DEBUG=1 npm run dev'],
    ['git SSH 地址', 'git clone git@github.com:org/repo.git'],
    ['release 分支名', '切到 release/2.3 再打 tag'],
    ['Java public.static', 'class A { public.static }'],
    ['包名@版本', 'npm i lodash@4.17.21'],
    ['/tmp 一般说明', '临时文件放在 /tmp/build 下'],
    ['npm scope', '@types/node@20.1.0'],
    ['Basic 英文词组', '开启 Basic Authentication 说明'],
    ['普通 token 数量', '本轮消耗 token: 500'],
    ['代码属性 .local', '读取 window.local 配置'],
  ];

  for (const [name, sample] of mustKeep) {
    assert.equal(findSensitiveRanges(sample).length, 0, `${name} 不应误伤：${sample}`);
    assert.equal(redactText(sample, true), sample, `${name} 应保持原样`);
  }
});

test('网页导出与长图共源去格式脱敏：粗体/行内代码/跨行换行/附图 alt 与敏感链接均严格一致，且不破坏 href', async () => {
  const privIp = ['10', '1', '2', '3'].join('.') + ':8080';
  const mail = 'alice@corp.example';
  const body = [
    '配置里 **password**: hunter2secret',
    '',
    '把 `token`: abcdefgh12345678 填进去',
    '',
    '请求头 Authorization: Bearer\nabcdefgh1234567890xyz',
    '',
    'password =\nhunter2multiline',
    '',
    `见 [监控](http://${privIp}/dash) 与 [负责人](mailto:${mail}) 以及 [${mail}](mailto:${mail})`,
  ].join('\n');

  const round = {
    key: 'r1',
    seq: 1,
    who: 'Covey',
    owner: [
      {
        key: 'o1',
        seq: 1,
        role: 'owner',
        status: 'done',
        body: '查一下配置',
        images: [{ id: 'img1', kind: 'sent', w: 100, h: 100, note: `截图来自 ${mail} 的 ${privIp}` }],
      },
    ],
    agent: { key: 'a1', seq: 2, role: 'agent', status: 'done', body },
  };
  const turns = roundsToShareTurns([round], new Map([['img1', 'data:image/png;base64,AAAA']]));
  const rawDoc = { title: '核对脱敏一致性', subtitle: '', theme: 'light', turns };

  // 1. 隐私条命中计数必须把粗体/行内代码/跨行/链接/附图 alt 全部检出
  const red = applyShareRedaction(rawDoc, { autoRedact: true, redactedBlockIds: new Set() });
  assert.ok(red.autoHitCount >= 9, `应检出全部敏感项（含格式内与附图 alt），实际 ${red.autoHitCount}`);
  assert.equal(red.activeAutoHitCount, red.autoHitCount);
  assert.equal(red.restoredHitCount, 0);

  // 2. 只读 HTML 不残留任何敏感原文，不向 href 属性注入 <span>，且 <img alt> 干净脱敏
  const html = renderShareDocument(red.doc);
  for (const leak of ['hunter2secret', 'abcdefgh12345678', 'abcdefgh1234567890xyz', 'hunter2multiline', privIp, mail]) {
    assert.ok(!html.includes(leak), `导出 HTML 不得泄露 ${leak}`);
  }
  assert.doesNotMatch(html, /href="[^"]*<span/u, '敏感链接不得向 href 属性注入脱敏 HTML 导致链接破损');
  assert.doesNotMatch(html, /alt="[^"]*\[\[已脱敏\]\]/u, '附图 alt 不应裸露内部标记字面量');
  assert.match(html, /alt="截图来自 已脱敏 的 已脱敏"/u, '附图 alt 须同步脱敏并转为可读文本');
  assert.match(html, /配置里 <span class="sh-redact"/u, '粗体键名脱敏后不残留孤立星号');
  assert.match(html, /把 <span class="sh-redact"/u, '行内代码键名脱敏后不残留孤立反引号');

  // 3. 长图 Canvas 共用同一份脱敏结果：跨行 Bearer / password 与粗体 / 行内代码均不进 fillText
  const prevDoc = globalThis.document;
  const prevImage = globalThis.Image;
  const fillTexts = [];
  const makeCtx = (rec) => ({
    fillStyle: '', strokeStyle: '', lineWidth: 0, globalAlpha: 1, font: '', textAlign: 'left', textBaseline: 'top',
    scale: () => {}, save: () => {}, restore: () => {}, clip: () => {},
    beginPath: () => {}, moveTo: () => {}, lineTo: () => {}, arcTo: () => {}, closePath: () => {},
    fill: () => {}, stroke: () => {}, fillRect: () => {},
    fillText: (t) => { if (rec) fillTexts.push(String(t)); },
    drawImage: () => {},
    measureText: (s) => ({ width: String(s).length * 8 }),
  });
  let seq = 0;
  globalThis.document = {
    createElement: () => {
      const idx = seq++;
      return {
        width: 0,
        height: 0,
        getContext: () => makeCtx(idx > 0),
        toBlob: (cb) => setTimeout(() => cb(new Blob(['png'], { type: 'image/png' })), 0),
      };
    },
  };
  globalThis.Image = class MockImage {
    set src(_v) {
      this.naturalWidth = 100;
      this.naturalHeight = 100;
      setTimeout(() => this.onload?.(), 0);
    }
  };
  try {
    await renderLongImageWithLayout(rawDoc, { width: 680, theme: 'light', redact: { auto: true, redactedBlocks: new Set() } });
    const painted = fillTexts.join('\n');
    for (const leak of ['hunter2secret', 'abcdefgh12345678', 'abcdefgh1234567890xyz', 'hunter2multiline', privIp, mail]) {
      assert.ok(!painted.includes(leak), `长图 Canvas 不得泄露 ${leak}，实际绘制：\n${painted}`);
    }
    assert.ok(painted.includes('已脱敏'), '长图 Canvas 应绘制脱敏胶囊');

    // 4. 单条还原：只放行某 1 条误伤/指定项，网页与长图同步还原该条，其余继续脱敏
    const targetHit = red.hits.find((h) => h.raw.includes('hunter2secret'));
    assert.ok(targetHit, '命中明细中应包含 password 赋值项');
    const restoredSet = toggleRestoredHit(new Set(), targetHit.id);
    const partial = applyShareRedaction(rawDoc, { autoRedact: true, redactedBlockIds: new Set(), restoredHitIds: restoredSet });
    assert.equal(partial.restoredHitCount, 1);
    assert.equal(partial.activeAutoHitCount, red.autoHitCount - 1);
    const partialHtml = renderShareDocument(partial.doc);
    assert.ok(partialHtml.includes('hunter2secret'), '单条还原后网页导出应放行该条原文');
    assert.ok(!partialHtml.includes('abcdefgh12345678'), '未还原的其余敏感项在网页导出仍须脱敏');

    fillTexts.length = 0;
    seq = 0;
    await renderLongImageWithLayout(rawDoc, {
      width: 680,
      theme: 'light',
      redact: { auto: true, redactedBlocks: new Set(), restoredHitIds: restoredSet },
    });
    const partialPainted = fillTexts.join('\n');
    assert.ok(partialPainted.includes('hunter2secret'), '单条还原后长图 Canvas 应同步放行该条原文');
    assert.ok(!partialPainted.includes('abcdefgh12345678'), '未还原的其余敏感项在长图 Canvas 仍须脱敏');
  } finally {
    globalThis.document = prevDoc;
    globalThis.Image = prevImage;
  }

  // 直接测试 redactMarkdownText 便捷接口与防御性 renderShareDocument 兜底
  assert.equal(redactMarkdownText('配置里 **password**: hunter2secret', true), '配置里 [[已脱敏]]');
  const defensiveHtml = renderShareDocument({
    title: '防御测试',
    turns: [{ role: 'agent', who: 'Covey', body: '见 [旧链接](http://[[已脱敏]]/x)' }],
  });
  assert.doesNotMatch(defensiveHtml, /href="[^"]*<span/u, '即使输入已带脱敏标记的 href 也不得渲染破损 <a>');
});

test('脱敏补齐与新误伤清零：JSON/Python字典/全角冒号/下划线强调/CLI 参数全拦截，max_tokens 等零误伤，80k 病态输入线性耗时，链接文字脱敏不破损', () => {
  const mustCatch = [
    ['JSON 引号键（代码块）', '```json\n{"password": "hunter2secret", "api_key": "Qx9fK2mZpL8vT3wR"}\n```', ['hunter2secret', 'Qx9fK2mZpL8vT3wR']],
    ['JSON 引号键（正文）', '配置是 {"password": "hunter2secret"}', ['hunter2secret']],
    ['Python 字典', "cfg = {'api_key': 'Qx9fK2mZpL8vT3wR'}", ['Qx9fK2mZpL8vT3wR']],
    ['下划线粗体键名', '__password__: hunter2secret', ['hunter2secret']],
    ['下划线斜体键名', '_password_: hunter2secret', ['hunter2secret']],
    ['全角冒号', 'password：hunter2secret', ['hunter2secret']],
    ['命令行 --password', 'mysql -u root --password hunter2secret', ['hunter2secret']],
    ['命令行 --token', 'curl --token Qx9fK2mZpL8vT3wR https://example.feishu.cn/docx/Abcdef12', ['Qx9fK2mZpL8vT3wR']],
  ];
  for (const [name, body, secrets] of mustCatch) {
    const r = applyShareRedaction(
      { title: 't', turns: [{ role: 'agent', who: 'Covey', body }] },
      { autoRedact: true, redactedBlockIds: new Set() },
    );
    const out = r.doc.turns[0].body;
    for (const s of secrets) {
      assert.ok(!out.includes(s), `${name} 不得残留原文 ${s}，实际：${out}`);
    }
    assert.ok(out.includes(REDACT_INLINE_TOKEN), `${name} 应替换为脱敏标记`);
  }

  const mustNotFalsePositive = [
    ['max_tokens 参数', '把 max_tokens=4096 调到 8192'],
    ['num_tokens 统计', '日志里 num_tokens=1532'],
    ['OAUTH 开关', 'OAUTH_ENABLED=true 时走单点登录'],
    ['bypass 开关', 'bypass=true 只在本地用'],
    ['author 参数', 'git log --author=alice 看提交'],
    ['passes 计数', 'test passes=12 fails=0'],
    ['settings.local.json', '改了 settings.local.json 里的端口'],
    ['docker-compose.local.yml', '用 docker-compose.local.yml 起服务'],
    ['app.env.local', '把变量写进 app.env.local 文件'],
    ['jdk.internal 包名', 'jdk.internal.misc.Unsafe 不能直接用'],
    ['this.state.private', 'const x = this.state.private;'],
    ['Bearer authentication 说明', '接口用 Bearer authentication 鉴权'],
    ['password 中文规则说明', 'password: 至少8位含大写'],
    ['public.key 文件', '把公钥存为 public.key 再上传'],
    ['中文令牌说明', '令牌：每个用户一份'],
    ['11 位字节数', '共处理 15012345678 字节'],
    ['fix/feat 词组', '提交前缀分 fix/feat 两类'],
  ];
  for (const [name, sample] of mustNotFalsePositive) {
    assert.equal(findSensitiveRanges(sample).length, 0, `${name} 不应误伤：${sample}`);
    assert.equal(redactText(sample, true), sample);
  }

  // 病态长输入（8 万字连续 TOKEN）必须在线性毫秒级完成
  const t0 = performance.now();
  const pathological = 'TOKEN'.repeat(16_000);
  assert.equal(findSensitiveRanges(pathological).length, 0);
  const dt = performance.now() - t0;
  assert.ok(dt < 200, `80k 病态输入耗时 ${dt.toFixed(1)}ms 超过 200ms 预算`);

  // 链接文字含脱敏项时，导出只读网页仍渲染为合法 <a> 而不碎成裸 Markdown
  const linkDoc = {
    title: '链接测试',
    turns: [{ role: 'agent', who: 'Covey', body: '打开 [文档 alice@corp.example](https://example.feishu.cn/docx/MockDoc12345678)' }],
  };
  const linkRed = applyShareRedaction(linkDoc, { autoRedact: true, redactedBlockIds: new Set() });
  const linkHtml = renderShareDocument(linkRed.doc);
  assert.ok(!linkHtml.includes('alice@corp.example'));
  assert.match(linkHtml, /<a href="https:\/\/example\.feishu\.cn\/docx\/MockDoc12345678"[^>]*>文档 <span class="sh-redact"[^>]*>已脱敏<\/span><\/a>/u, '链接文字脱敏后须保留合法 <a> 而不退化为裸 Markdown');

  // 超长附图说明先脱敏再截断，尾部令牌不会因先截断漏检，且截断补省略号
  const longNote = `${'正常说明'.repeat(42)} 邮箱 secret@corp.example 结尾`;
  const longTurns = roundsToShareTurns(
    [{ key: 'r1', seq: 1, who: 'Covey', owner: [{ key: 'o1', seq: 1, role: 'owner', status: 'done', body: '看图', images: [{ id: 'im1', kind: 'sent', w: 100, h: 100, note: longNote }] }], agent: null }],
    new Map([['im1', 'data:image/png;base64,AAAA']]),
  );
  const longRed = applyShareRedaction({ title: '长附图说明', turns: longTurns }, { autoRedact: true, redactedBlockIds: new Set() });
  assert.equal(longRed.autoHitCount, 1, '超 160 字位置后的附图敏感信息须照常命中脱敏');
  assert.ok(!longRed.doc.turns[0].images[0].alt.includes('secret@corp.example'));
  assert.ok(longRed.doc.turns[0].images[0].alt.endsWith('…'), '脱敏后截断须补省略号');
});

test('增减勾选轮次后手动涂红与单条还原不漂移：机密正文与附图绝不漏出到长图、飞书文档与只读网页，且兼容无 key 旧调用', async () => {
  const mk = (key, role, body, extra = {}) => ({
    key,
    seq: 1,
    role,
    body,
    status: 'done',
    started_at: 1_765_000_000,
    ended_at: 1_765_000_060,
    ...extra,
  });
  const safeImgUrl = 'data:image/png;base64,U0FGRUlNRw==';
  const secretImgUrl = 'data:image/png;base64,U0VDUkVUSU1H';
  const imgMap = new Map([
    ['img1', safeImgUrl],
    ['img2', secretImgUrl],
  ]);
  const ALL = [
    {
      key: 'r1',
      seq: 1,
      who: '负责人',
      owner: [mk('o1', 'owner', '上周进度怎样', { images: [{ id: 'img1', kind: 'sent', w: 100, h: 100, note: '公开进度图' }] })],
      agent: mk('a1', 'agent', '上周按计划推进，没有风险。'),
    },
    {
      key: 'r2',
      seq: 2,
      who: '负责人',
      owner: [mk('o2', 'owner', '预算和联系人呢', { images: [{ id: 'img2', kind: 'sent', w: 100, h: 100, note: '内部预算表' }] })],
      agent: mk('a2', 'agent', '机密：项目代号 Falcon，预算 300 万，下月裁 4 人。\n\n公开联系人 dev@corp.example 可外发。'),
    },
  ];
  const pick = (keys) => ALL.filter((r) => keys.includes(r.key));
  const validIdsOf = (rounds) => {
    const built = shareTurnsOf(rounds);
    const ids = new Set(extractShareBlocks(built.turns).map((b) => b.id));
    built.imageCounts.forEach((n, ti) => {
      const turn = built.turns[ti];
      for (let ii = 0; ii < n; ii += 1) ids.add(turn?.key ? imageBlockId(turn, ii, ti) : imageBlockId(ti, ii));
    });
    return ids;
  };

  // 1) 仅选第 2 轮时，手动涂红机密正文段与内部预算表附图，同时单条还原第 2 轮里的公开联系人邮箱
  const onlyR2 = pick(['r2']);
  const r2Turns = shareTurnsOf(onlyR2, imgMap).turns;
  const r2Blocks = extractShareBlocks(r2Turns);
  const secretPara = r2Blocks.find((b) => b.preview.includes('Falcon'));
  const secretImg = r2Blocks.find((b) => b.kind === 'image');
  assert.ok(secretPara && secretImg, '应能提取第 2 轮机密段落与附图块');

  const manualState = new Set([secretPara.id, secretImg.id]);
  const r2InitRed = applyShareRedaction(
    { title: '分享', subtitle: '', turns: r2Turns, theme: 'light' },
    { autoRedact: true, redactedBlockIds: manualState },
  );
  const mailHit = r2InitRed.hits.find((h) => h.raw === 'dev@corp.example');
  assert.ok(mailHit, '应检出第 2 轮邮箱命中');
  const restoredState = new Set([mailHit.id]);

  // 2) 在左栏往前加勾第 1 轮（变成 [r1, r2]），模拟 ShareModal 过滤出当前有效涂红集合
  const both = pick(['r1', 'r2']);
  const activeManual = idsOf(idsKey(manualState, validIdsOf(both)));
  assert.equal(activeManual.size, 2, '前插第 1 轮后，第 2 轮的段落与附图涂红编号须全部保留');

  // 2a) 飞书文档导出：机密原文不漏出、第 1 轮无害内容不被误涂、单条还原的邮箱仍保持放行
  const docOut = applyShareRedaction(
    { title: '分享', subtitle: '', turns: roundsToShareTurns(both) },
    { autoRedact: true, redactedBlockIds: activeManual, restoredHitIds: restoredState },
  );
  const md = shareDocMarkdown(docOut.doc);
  assert.ok(!md.includes('Falcon') && !md.includes('300 万'), `增勾前轮后飞书文档不得泄露已涂红机密：\n${md}`);
  assert.ok(md.includes('没有风险'), '增勾前轮后第 1 轮无害回答不得被漂移误涂');
  assert.ok(md.includes('【已隐私涂红】'), '第 2 轮被涂段落应保留涂红占位');
  assert.ok(md.includes('dev@corp.example'), '增勾前轮后第 2 轮已单条还原的邮箱不应失效');

  // 2b) 只读网页导出：机密正文和被涂附图 dataUrl 均剔除，第 1 轮公开附图完好保留
  const webOut = applyShareRedaction(
    { title: '分享', subtitle: '', turns: roundsToShareTurns(both, imgMap), theme: 'light' },
    { autoRedact: true, redactedBlockIds: activeManual, restoredHitIds: restoredState },
  );
  const html = renderShareDocument(webOut.doc);
  assert.ok(!html.includes('Falcon') && !html.includes('300 万'), '增勾前轮后网页导出不得泄露机密正文');
  assert.ok(!html.includes(secretImgUrl), '增勾前轮后网页导出不得泄露已涂红附图');
  assert.ok(html.includes(safeImgUrl), '增勾前轮后第 1 轮无害附图须正常保留');
  assert.ok(html.includes('没有风险'), '增勾前轮后第 1 轮正文须正常保留');
  assert.match(html, /class="sh-redact-blk"/u);

  // 2c) 长图 Canvas：机密原文不进 fillText、被涂附图不加载绘制、命中框绑定同一稳定编号
  const prevDoc = globalThis.document;
  const prevImage = globalThis.Image;
  const fillTexts = [];
  const loadedSrcs = [];
  const drawnSrcs = [];
  const makeCtx = (rec) => ({
    fillStyle: '', strokeStyle: '', lineWidth: 0, globalAlpha: 1, font: '', textAlign: 'left', textBaseline: 'top',
    scale: () => {}, save: () => {}, restore: () => {}, clip: () => {},
    beginPath: () => {}, moveTo: () => {}, lineTo: () => {}, arcTo: () => {}, closePath: () => {},
    fill: () => {}, stroke: () => {}, fillRect: () => {},
    fillText: (t) => { if (rec) fillTexts.push(String(t)); },
    drawImage: (im) => { if (rec) drawnSrcs.push(im?.src); },
    measureText: (s) => ({ width: String(s).length * 8 }),
  });
  let cseq = 0;
  globalThis.document = {
    createElement: () => {
      const idx = cseq++;
      return {
        width: 0,
        height: 0,
        getContext: () => makeCtx(idx > 0),
        toBlob: (cb) => setTimeout(() => cb(new Blob(['png'], { type: 'image/png' })), 0),
      };
    },
  };
  globalThis.Image = class MockImage {
    set src(v) {
      this._src = v;
      loadedSrcs.push(v);
      this.naturalWidth = 100;
      this.naturalHeight = 100;
      setTimeout(() => this.onload?.(), 0);
    }
    get src() {
      return this._src;
    }
  };
  try {
    const imgRes = await renderLongImageWithLayout(
      { title: '分享', subtitle: '', turns: roundsToShareTurns(both, imgMap), theme: 'light' },
      { width: 680, theme: 'light', redact: { auto: true, redactedBlocks: activeManual, restoredHitIds: restoredState } },
    );
    const painted = fillTexts.join('\n');
    assert.ok(!painted.includes('Falcon') && !painted.includes('300 万'), `长图 Canvas 不得绘制已涂红机密：\n${painted}`);
    assert.ok(painted.includes('没有风险'), '长图 Canvas 须正常绘制第 1 轮无害回答');
    assert.ok(!loadedSrcs.includes(secretImgUrl) && !drawnSrcs.includes(secretImgUrl), '被涂红的附图不得预加载或画上画布');
    assert.ok(drawnSrcs.includes(safeImgUrl), '第 1 轮公开附图须正常画上画布');
    assert.equal(imgRes.blocks.find((b) => b.id === secretPara.id)?.redacted, true, '长图命中框须沿用同一稳定段落编号');
    assert.equal(imgRes.blocks.find((b) => b.id === secretImg.id)?.redacted, true, '长图命中框须沿用同一稳定附图编号');
  } finally {
    globalThis.document = prevDoc;
    globalThis.Image = prevImage;
  }

  // 3) 临时取消第 2 轮只留第 1 轮，第 1 轮 0 涂红；重新勾回第 2 轮后原涂红自动恢复生效
  const onlyR1 = pick(['r1']);
  const activeR1 = idsOf(idsKey(manualState, validIdsOf(onlyR1)));
  assert.equal(activeR1.size, 0, '取消第 2 轮后第 1 轮不应继承任何涂红');
  const rechecked = idsOf(idsKey(manualState, validIdsOf(pick(['r1', 'r2']))));
  assert.deepEqual([...rechecked].sort(), [...activeManual].sort(), '重新勾回第 2 轮后原涂红须自动恢复');

  // 4) 兼容旧调用方：手工构造不带 key 的 ShareTurn 仍按 t{turnIndex} 生成与匹配
  const legacyTurns = [
    { role: 'owner', who: '我', body: '旧格式提问' },
    { role: 'agent', who: 'Covey', body: '旧格式回答' },
  ];
  assert.deepEqual(extractShareBlocks(legacyTurns).map((b) => b.id), ['t0:owner', 't1:b0']);
});
