const assert = require('node:assert/strict');
const {once} = require('node:events');
const {cp, mkdir, mkdtemp, readFile, readdir, realpath, rename, rm, writeFile, appendFile} = require('node:fs/promises');
const {tmpdir} = require('node:os');
const {join, resolve} = require('node:path');
const {before, after, test} = require('node:test');
const {_electron} = require('playwright');

const root = resolve(__dirname, '..');
const source = '姓名：张甲\n联系电话：13800138000\n业务流水号：2031021800004271\n统一社会信用代码：91000000MA0REDAC1X\n备注：材料已核对。';
const password = '仅用于回归的示例密码';
const channel = (page, name) => page.getByRole('button', {name, exact: true});
const role = (page, name) => page.getByRole('dialog', {name, exact: true});
let fixture, temp;

before(async () => {
  temp = await mkdtemp(join(tmpdir(), 'lr-'));
  // Keep module lookup local and leave the real installed application untouched.
  fixture = await mkdtemp(join(root, 'node_modules', '.desktop-test-'));
  await mkdir(join(fixture, 'build'));
  for (const file of await readdir(join(root, 'build'))) {
    if (file.endsWith('.cjs') || file === 'engine') {
      await cp(join(root, 'build', file), join(fixture, 'build', file), {recursive: true});
    }
  }
  await cp(join(root, 'dist'), join(fixture, 'dist'), {recursive: true});
  await cp(join(__dirname, 'desktop-inference.cjs'), join(fixture, 'build', 'inference-worker.cjs'));
  const manifest = require('../package.json');
  await writeFile(join(fixture, 'package.json'), JSON.stringify({...manifest, main: 'fixture.cjs'}));
  await writeFile(join(fixture, 'fixture.cjs'), `
    const {net} = require('electron');
    net.fetch = async url => {
      if (!url.endsWith('/releases/latest')) throw new Error('Unexpected network request');
      const tag = 'v99.0.0';
      const platform = process.platform === 'win32' ? 'windows' : process.platform === 'darwin' ? 'macos' : 'linux';
      const ext = platform === 'linux' ? 'tar.gz' : 'zip';
      return new Response(JSON.stringify({tag_name: tag, assets: [
        {name: 'LegalRedactor-99.0.0-' + platform + '-' + process.arch + '.' + ext, size: 420000000, state: 'uploaded'}
      ]}));
    };
    require('./build/main.cjs');
  `);
  await mkdir(join(temp, 'model'));
  await writeFile(join(temp, 'model', 'otter.onnx'), '');
});

after(async () => {
  for (const path of [fixture, temp]) if (path) await rm(path, {recursive: true, force: true, maxRetries: 4});
});

async function open(t, {provider = 'auto', model = true, mode = 'ok', profile, env: extra = {}} = {}) {
  const directory = profile ?? await mkdtemp(join(temp, 'p-'));
  const settings = join(directory, 'preferences', 'settings.json');
  const log = join(directory, 'worker.log');
  const behavior = join(directory, 'mode.txt');
  if (!profile) {
    await mkdir(join(directory, 'preferences'));
    await writeFile(settings, JSON.stringify({inference: {provider}, updates: {automatic: true, lastAttempt: Date.now()}}));
  }
  await writeFile(log, '');
  await writeFile(behavior, mode);
  const env = {...process.env, ...extra, REDACTOR_USER_DATA: directory, DESKTOP_TEST_LOG: log, DESKTOP_TEST_MODE: behavior};
  delete env.ELECTRON_RUN_AS_NODE;
  delete env.REDACTOR_RULES_ONLY;
  if (model) env.REDACTOR_ONNX_DIR = join(temp, 'model');
  else delete env.REDACTOR_ONNX_DIR;
  const args = ['--disable-background-timer-throttling', '--disable-renderer-backgrounding', fixture];
  if (process.platform === 'win32') args.unshift('--disable-gpu');
  if (process.platform === 'linux') args.unshift('--no-sandbox');
  const app = await _electron.launch({
    executablePath: process.env.ELECTRON_BIN || require('electron'), args, env, timeout: 60000,
  });
  const child = app.process();
  const close = async () => {
    if (child.exitCode !== null || child.signalCode !== null) return;
    const exited = once(child, 'exit');
    const deadline = setTimeout(() => child.kill(), 5000);
    void app.evaluate(({app}) => { setImmediate(() => app.exit(0)); }).catch(() => {});
    try {
      await exited;
    } finally {
      clearTimeout(deadline);
    }
  };
  t.after(close);
  const page = await app.firstWindow({timeout:60000});
  page.setDefaultTimeout(15000);
  return {app, page, close, directory, settings, behavior, ops: async () => (await readFile(log, 'utf8')).trim().split('\n')};
}

async function add(page, title, text = source) {
  await channel(page, '添加文本材料').first().click();
  const dialog = role(page, '添加文本材料');
  await dialog.getByLabel('材料名称').fill(title);
  await dialog.locator('textarea').fill(text);
  await channel(dialog, '添加并识别').click();
}

async function waitForOp(project, expected) {
  for (let attempt = 0; attempt < 120; attempt++) {
    if ((await project.ops()).includes(expected)) return;
    await new Promise(resolve => setTimeout(resolve, 35));
  }
  assert.fail('Missing worker event: ' + expected);
}

function viaMenu(app, label) {
  return app.evaluate(({BrowserWindow, Menu}, label) => {
    const window = BrowserWindow.getAllWindows().find(item => !item.webContents.getURL().includes('settings=1'));
    const item = Menu.getApplicationMenu().items.find(item => item.label === '文件').submenu.items.find(item => item.label === label);
    item.click(item, window, {});
  }, label);
}

const output = page => page.locator('#output-text');
const settingsWindow = ({app, page}, section) => Promise.all([
  app.waitForEvent('window'), page.evaluate(section => window.redaction.openSettings(section), section),
]).then(([settings]) => settings);
const count = async (project, op) => (await project.ops()).filter(value => value === op).length;

async function waitForCount(project, op, expected) {
  for (let attempt = 0; attempt < 120; attempt++) {
    if (await count(project, op) >= expected) return;
    await new Promise(resolve => setTimeout(resolve, 35));
  }
  assert.fail(`Expected ${expected} worker events: ${op}`);
}

for (const phase of ['prepare', 'predict']) {
  test('取消 GPU ' + phase + ' 时结束推理进程，并可重新识别', async t => {
    const project = await open(t, {mode: 'hold-' + phase});
    const {page, behavior} = project;
    await add(page, '待取消材料');
    await waitForOp(project, phase + ':webgpu');
    await channel(page, '取消识别').click();
    await channel(page, '重新识别').waitFor();
    await writeFile(behavior, 'ok');
    await channel(page, '重新识别').click();
    await output(page).getByText(/【电话/u).first().waitFor();
    assert.equal(await count(project, 'start'), 2);
    assert.equal(await count(project, 'complete:webgpu'), 1);
  });
}

test('推理空闲后结束进程，下次识别重新启动', async t => {
  const project = await open(t, {env: {REDACTOR_INFERENCE_IDLE_MS: '300'}});
  await add(project.page, '首份材料');
  await waitForCount(project, 'complete:webgpu', 1);
  const started = await count(project, 'start');
  await new Promise(resolve => setTimeout(resolve, 900));
  await add(project.page, '空闲后的材料');
  await waitForCount(project, 'complete:webgpu', 2);
  assert.equal(await count(project, 'start'), started + 1);
});

test('切换推理设备后结束原进程，新设备重新加载', async t => {
  const project = await open(t);
  await add(project.page, '首份材料');
  await waitForCount(project, 'complete:webgpu', 1);
  assert.equal(await count(project, 'start'), 1);
  const settings = await settingsWindow(project, 'inference');
  await settings.getByRole('combobox', {name: '推理设备'}).selectOption('cpu');
  await channel(settings, '应用').click();
  await settings.getByText('设置已应用。').waitFor();
  await add(project.page, '改用 CPU 的材料');
  await waitForCount(project, 'complete:cpu', 1);
  assert.equal(await count(project, 'start'), 2);
});

for (const change of ['title', 'mapping']) {
  test(change === 'title' ? '识别期间重命名另一份材料只计算一轮' : '识别期间更改映射会基于新映射重新提交', async t => {
    const {crossCategoryProject} = require('./mapping-fixture.cjs');
    const {readProject, writeProject} = require('../build/project-file.cjs');
    const project = await open(t, {provider: 'cpu', mode: 'hold'});
    const {app, page, directory, behavior} = project;
    const path = join(directory, '同时复核.lrproj');
    await writeProject(path, crossCategoryProject());
    await app.evaluate(({dialog}, path) => {
      dialog.showOpenDialog = async () => ({canceled:false, filePaths:[path]});
    }, path);
    await channel(page.getByRole('tabpanel', {name:'脱敏'}), '打开项目').click();
    await page.locator('.material-row').filter({hasText:'合成笔录'}).waitFor();
    await add(page, '待识别笔录', '经确认，工作人员已经核对清单并按通知完成交接。\n联系电话：13800138000');
    await waitForOp(project, 'predict:cpu');

    const response = await page.evaluate(kind => window.redaction.engine(kind === 'title'
      ? {op:'renameMaterial', materialId:'1', title:'修正后的材料名'}
      : {op:'apply', change:{mode:'rename', groupId:'person', code:'【修改后的代号】'}}), change);
    assert.equal('issue' in response, false);
    await writeFile(behavior, 'ok');
    await output(page).getByText(/【电话/u).first().waitFor();
    const events = (await readFile(join(directory, 'diagnostics.jsonl'), 'utf8')).trim().split('\n').map(JSON.parse);
    assert.equal(events.filter(row => row.stage === 'analysis').length, change === 'title' ? 1 : 2);
    assert.equal((await project.ops()).filter(op => op === 'predict:cpu').length, 1);
    await page.evaluate(() => window.redaction.saveProject());
    const {state} = await readProject(path);
    if (change === 'title') {
      assert.equal(state.materials[0].title, '修正后的材料名');
      const row = page.locator('.mapping-toggle').filter({hasText:'【柳某甲】'});
      await row.click();
      await page.locator('.position-list').getByText(/修正后的材料名/u).first().waitFor();
    } else {
      assert.equal(state.groups.person.code, '【修改后的代号】');
      await page.locator('.mapping-toggle').filter({hasText:'【修改后的代号】'}).waitFor();
    }
  });
}

for (const phase of ['prepare', 'predict']) {
  test('自动模式的 GPU ' + phase + ' 失败后用 CPU 重试一次', async t => {
    const project = await open(t, {mode: 'fail-' + phase});
    await add(project.page, '自动回退');
    await output(project.page).getByText(/【电话/u).first().waitFor();
    const ops = await project.ops();
    assert.ok(ops.includes(phase + ':webgpu'));
    assert.equal(ops.filter(value => value === 'prepare:cpu').length, 1);
    assert.ok(ops.includes('complete:cpu'));
    assert.equal(JSON.parse(await readFile(project.settings, 'utf8')).inference.provider, 'auto');
  });

  test('自动模式的 GPU ' + phase + ' 超时后终止进程并用 CPU 重试', async t => {
    const project = await open(t, {mode: 'hold-' + phase, env: {REDACTOR_INFERENCE_TIMEOUT_MS: '300'}});
    await add(project.page, '超时回退');
    await output(project.page).getByText(/【电话/u).first().waitFor();
    const ops = await project.ops();
    assert.ok(ops.includes(phase + ':webgpu'));
    assert.equal(await count(project, 'start'), 2);
    assert.ok(ops.includes('complete:cpu'));
    assert.equal(JSON.parse(await readFile(project.settings, 'utf8')).inference.provider, 'auto');
  });
}

test('手动设备不因自动超时而切到 CPU', async t => {
  const project = await open(t, {provider: 'webgpu', mode: 'hold-predict', env: {REDACTOR_INFERENCE_TIMEOUT_MS: '250'}});
  await add(project.page, '手动等待');
  await waitForOp(project, 'predict:webgpu');
  await new Promise(resolve => setTimeout(resolve, 600));
  assert.ok(!(await project.ops()).some(value => value.endsWith(':cpu')));
  await writeFile(project.behavior, 'ok');
  await output(project.page).getByText(/【电话/u).first().waitFor();
  assert.ok((await project.ops()).includes('complete:webgpu'));
  assert.equal(await count(project, 'start'), 1);
});

test('手动设备报错后保留材料及其偏好', async t => {
  const project = await open(t, {provider: 'webgpu', mode: 'fail-predict'});
  await add(project.page, '手动设备失败');
  await project.page.getByText('所选设备无法完成识别。请在设置中重新选择或重试。', {exact: true}).waitFor();
  assert.ok((await project.ops()).includes('predict:webgpu'));
  assert.ok(!(await project.ops()).some(value => value.endsWith(':cpu')));
  assert.match(await project.page.locator('#source-text').textContent(), /13800138000/u);
});

test('添加材料前在应用内确认，取消后保留表单', async t => {
  const {page} = await open(t, {provider: 'cpu'});
  await add(page, '已有材料');
  await output(page).getByText(/【电话/u).first().waitFor();
  const confirmation = role(page, '原文有未应用的修改');
  await channel(page, '编辑原文').click();
  await page.getByRole('textbox', {name: '编辑材料原文'}).fill('尚未应用的草稿');
  await add(page, '新增材料', '新增材料的正文。');
  await confirmation.getByText('要放弃修改并添加新材料吗？').waitFor();
  await channel(confirmation, '取消').click();
  const importer = role(page, '添加文本材料');
  await importer.waitFor();
  assert.equal(await importer.locator('textarea').inputValue(), '新增材料的正文。');
  await channel(importer, '添加并识别').click();
  await channel(confirmation, '放弃并添加').click();
  await importer.waitFor({state: 'hidden'});
  await page.locator('#source-text').getByText('新增材料的正文。').waitFor();
});

test('项目覆盖确认取消后保留原文件和保存表单，确认后才替换', async t => {
  const {app, page, directory} = await open(t, {provider: 'cpu'});
  await app.evaluate(({dialog}, path) => {
    dialog.showOpenDialog = async () => ({canceled: false, filePaths: [path]});
  }, directory);
  const path = join(directory, '已有项目.lrproj');
  const previous = Buffer.from('已有文件的内容');
  await writeFile(path, previous);
  const displayedPath = await realpath(path);
  await add(page, '准备保存的材料');
  await output(page).getByText(/【电话/u).first().waitFor();
  await viaMenu(app, '保存项目');
  const save = role(page, '保存项目');
  await save.getByLabel('文件名').fill('已有项目');
  await channel(save, '更改…').click();
  await save.getByText(directory, {exact: true}).waitFor();
  const button = channel(save, '保存');
  const confirmation = role(page, '要替换已有的项目文件吗？');
  await button.click();
  await confirmation.getByText(displayedPath, {exact: true}).waitFor();
  await page.keyboard.press('Enter');
  await confirmation.waitFor({state: 'hidden'});
  assert.equal(await save.getByLabel('文件名').inputValue(), '已有项目');
  assert.deepEqual(await readFile(path), previous);
  await button.click();
  await channel(confirmation, '替换').click();
  await page.locator('#redact-panel').getByText('项目已保存', {exact: true}).waitFor();
  const {state} = await require('../build/project-file.cjs').readProject(path);
  assert.equal(state.materials[0].title, '准备保存的材料');
});

test('启动时在应用内提示不可用设备并可跳转到推理设置', async t => {
  const unavailable = 'webgpu:missing-device';
  const {app, page, settings} = await open(t, {provider: unavailable});
  const confirmation = role(page, '所选推理设备不可用');
  await confirmation.waitFor();
  const [inference] = await Promise.all([app.waitForEvent('window'), channel(confirmation, '重新选择').click()]);
  await inference.getByRole('heading', {name: '推理设置'}).waitFor();
  assert.equal(JSON.parse(await readFile(settings, 'utf8')).inference.provider, unavailable);
});

test('视图设置保存失败时在窗口内提示并保留原值', async t => {
  const {app, page, settings} = await open(t);
  await page.getByRole('heading', {name: '法律文档脱敏'}).waitFor();
  await rename(settings, settings + '.bak');
  await mkdir(settings);
  await app.evaluate(({BrowserWindow, Menu}) => {
    const item = Menu.getApplicationMenu().getMenuItemById('view-lineNumbers');
    item.click({}, BrowserWindow.getAllWindows()[0], {});
  });
  const confirmation = role(page, '无法保存视图设置。');
  await channel(confirmation, '知道了').click();
  await confirmation.waitFor({state: 'hidden'});
  assert.equal(await page.evaluate(async () => (await window.redaction.preferences()).settings.view.lineNumbers), false);
});

test('关闭设置时可在应用内继续编辑或放弃修改', async t => {
  const project = await open(t, {model: false});
  const settings = await settingsWindow(project, 'habits');
  const window = await project.app.browserWindow(settings);
  const remember = settings.getByRole('checkbox', {name: '记忆上次打开的文件夹'});
  const confirmation = role(settings, '要放弃未应用的设置吗？');
  await remember.check();
  const requestClose = () => window.evaluate(window => window.close());

  await requestClose();
  await confirmation.waitFor();
  await settings.keyboard.press('Escape');
  await confirmation.waitFor({state: 'hidden'});
  assert.equal(await remember.isChecked(), true);

  await requestClose();
  await channel(confirmation, '继续编辑').click();
  await confirmation.waitFor({state: 'hidden'});
  assert.equal(await remember.isChecked(), true);

  await requestClose();
  await confirmation.waitFor();
  const closed = settings.waitForEvent('close');
  await channel(confirmation, '放弃修改').click().catch(async error => {
    if (!/closed/i.test(String(error?.message ?? error))) throw error;
    await closed;
  });
  await closed;
  const reopened = await settingsWindow(project, 'habits');
  const reopenedRemember = reopened.getByRole('checkbox', {name: '记忆上次打开的文件夹'});
  await reopenedRemember.waitFor();
  assert.equal(await reopenedRemember.isChecked(), false);

  await reopenedRemember.check();
  await channel(reopened, '应用').click();
  await reopened.getByText('设置已应用。').waitFor();
  const reopenedWindow = await project.app.browserWindow(reopened);
  await Promise.all([reopened.waitForEvent('close'), reopenedWindow.evaluate(window => window.close())]);
});

test('无模型时可应用偏好，重启可读，更新提醒可打开更新页', async t => {
  const project = await open(t, {model: false});
  const settings = await settingsWindow(project, 'inference');
  const device = settings.getByRole('combobox', {name: '推理设备'});
  await device.locator('option[value="gpu"]').waitFor({state: 'attached'});
  await device.selectOption('gpu');
  const backend = settings.getByRole('combobox', {name: '推理后端'});
  assert.equal(await backend.inputValue(), 'webgpu');
  assert.equal(JSON.parse(await readFile(project.settings, 'utf8')).inference.provider, 'auto');
  await channel(settings, '应用').click();
  await settings.getByText('设置已应用。').waitFor();
  assert.deepEqual(await project.ops(), ['start', 'discover']);
  await project.close();

  const resumed = await open(t, {profile: project.directory, model: false});
  const updated = await settingsWindow(resumed, 'inference');
  const restored = updated.getByRole('combobox', {name: '推理设备'});
  await restored.locator('option[value="gpu"]').waitFor({state: 'attached'});
  assert.equal(await restored.inputValue(), 'gpu');
  assert.equal(await updated.getByRole('combobox', {name: '推理后端'}).inputValue(), 'webgpu');
  await channel(updated, '软件更新').click();
  await channel(updated, '立即检查').click();
  await updated.getByText('发现新版 99.0.0 · 420 MB').waitFor();
  const badge = channel(resumed.page, '发现新版 99.0.0');
  await badge.waitFor();
  await channel(updated, '常规').click();
  await badge.click();
  await updated.getByRole('heading', {name: '软件更新'}).waitFor();
  await channel(updated, '下载').waitFor();
});

test('手动选择 CPU 时可加减与输入线程数，重启保留且应用后重启推理进程', async t => {
  const project = await open(t);
  const settings = await settingsWindow(project, 'inference');
  await settings.getByText('已选设备 Fixture GPU').waitFor();
  assert.equal(await settings.getByRole('textbox', {name: '线程数'}).count(), 0);
  await settings.getByRole('combobox', {name: '推理设备'}).selectOption('cpu');
  assert.equal(await settings.getByText(/已选设备|当前使用/u).count(), 0);
  const threads = settings.getByRole('textbox', {name: '线程数'});
  await threads.waitFor();
  await threads.fill('2');
  await settings.getByRole('button', {name: '增加线程数'}).click();
  assert.equal(await threads.inputValue(), '3');
  await channel(settings, '应用').click();
  await settings.getByText('设置已应用。').waitFor();
  assert.equal(await settings.getByText(/已选设备|当前使用/u).count(), 0);
  assert.equal(JSON.parse(await readFile(project.settings, 'utf8')).inference.cpuThreads, 3);
  await add(project.page, '三线程材料');
  await waitForOp(project, 'prepare:cpu:3');
  await waitForOp(project, 'complete:cpu');
  await settings.getByRole('button', {name: '减少线程数'}).click();
  assert.equal(await threads.inputValue(), '2');
  await channel(settings, '应用').click();
  await settings.getByText('设置已应用。').waitFor();
  await add(project.page, '两线程材料');
  await waitForOp(project, 'prepare:cpu:2');
  await project.close();

  const resumed = await open(t, {profile: project.directory});
  const reopened = await settingsWindow(resumed, 'inference');
  assert.equal(await reopened.getByRole('combobox', {name: '推理设备'}).inputValue(), 'cpu');
  assert.equal(await reopened.getByRole('textbox', {name: '线程数'}).inputValue(), '2');
});

async function renameMapping(page, previous, next) {
  const mapping = page.locator('.mapping').filter({has: channel(page, `张甲 → 【${previous}】`)});
  await channel(mapping, '编辑').click();
  const adjustment = page.getByRole('region', {name: '编辑映射'});
  await adjustment.getByLabel('代号').fill(next);
  assert.equal(await adjustment.getByText('影响预览').count(), 0);
  await channel(adjustment, '保存').click();
  await output(page).getByText(`【${next}】`, {exact: true}).waitFor();
}

test('加密项目重开保留共享代号，保存冲突保留当前修改与原文件', async t => {
  const project = await open(t, {provider: 'cpu'});
  const {app, page, directory} = project;
  await add(page, '首次笔录');
  await output(page).getByText('【张某1】', {exact: true}).waitFor();
  await add(page, '补充笔录', '姓名：张甲\n联系电话：13800138000\n补充说明已核对。');
  await output(page).getByText(/补充说明已核对。/u).last().waitFor();
  await renameMapping(page, '张某1', '当事人甲');

  await app.evaluate(({dialog}, path) => {
    dialog.showOpenDialog = async () => ({canceled: false, filePaths: [path]});
  }, directory);
  await viaMenu(app, '保存项目');
  const save = role(page, '保存项目');
  await save.getByLabel('文件名').fill('合成项目');
  await channel(save, '更改…').click();
  await save.getByText(directory, {exact: true}).waitFor();
  await save.getByRole('switch', {name: '密码保护'}).check();
  await save.getByLabel('新密码').fill(password);
  await save.getByLabel('确认密码').fill(password);
  await channel(save, '保存').click();
  await page.locator('#redact-panel').getByText('项目已保存', {exact: true}).waitFor();
  const path = join(directory, '合成项目.lrproj');
  const saved = await readFile(path);
  assert.equal(saved.subarray(0, 10).toString(), 'LRPROJ-ENC');

  await renameMapping(page, '当事人甲', '未保存代号');
  await appendFile(path, '模拟外部文件修改');
  const externallyChanged = await readFile(path);
  await viaMenu(app, '保存项目');
  await page.locator('#redact-panel').getByText(/项目文件已在外部移动或更改/u).waitFor();
  assert.deepEqual(await readFile(path), externallyChanged);
  await output(page).getByText('【未保存代号】', {exact: true}).waitFor();
  await project.close();
  await writeFile(path, saved);

  const reopen = await open(t, {provider: 'cpu'});
  await reopen.app.evaluate(({dialog}, path) => {
    dialog.showOpenDialog = async () => ({canceled: false, filePaths: [path]});
  }, path);
  await channel(reopen.page.getByRole('tabpanel', {name: '脱敏'}), '打开项目').click();
  const unlock = role(reopen.page, '解锁项目');
  await unlock.getByLabel('项目密码').fill(password);
  await channel(unlock, '解锁').click();
  await output(reopen.page).getByText('【当事人甲】', {exact: true}).waitFor();
  await reopen.page.getByText('首次笔录', {exact: true}).first().click();
  await output(reopen.page).getByText('【当事人甲】', {exact: true}).waitFor();
});

test('搜索派生代号找到跨类别目标，预览三处后合并并撤销', async t => {
  const {crossCategoryProject} = require('./mapping-fixture.cjs');
  const {writeProject} = require('../build/project-file.cjs');
  const {app, page, directory} = await open(t, {provider: 'cpu', model: false});
  const path = join(directory, '跨类别复核.lrproj');
  const state = crossCategoryProject();
  const original = state.materials[0];
  const first = original.decisions[0];
  first.aliasType = '曾用名';
  first.replacement = '【柳某甲-曾用名1】';
  const lastTwo = original.decisions.splice(-2);
  const offset = original.text.lastIndexOf('\n', lastTwo[0].start - 1) + 1;
  state.materials.push({...original, id:'2', title:'补充材料', text:original.text.slice(offset),
    decisions:lastTwo.map(row => ({...row, start:row.start - offset, end:row.end - offset}))});
  const extra = {...original, id:'3', title:'其他材料', text:'', decisions:[]};
  const names = [...Array.from({length:20}, (_, index) => `模拟单位${index + 1}`), '柳明传'];
  for (const [index, name] of names.entries()) {
    const id = `extra-${index + 1}`;
    const type = index === names.length - 1 ? 'person' : 'organization';
    const code = type === 'person' ? '【柳某乙】' : `【单位${index + 1}】`;
    const start = extra.text.length;
    extra.text += name + '\n';
    extra.decisions.push({...first, id:index + 1, original:name, start, end:start + name.length, group:id,
      replacement:code, aliasType:'', match:undefined, name:null, type});
    state.groups[id] = {id, type, primary:name, code};
  }
  state.materials.push(extra);
  state.nextMaterialId = 4;
  original.text = original.text.slice(0, offset);
  await writeProject(path, state);
  await app.evaluate(({dialog}, path) => {
    dialog.showOpenDialog = async () => ({canceled:false, filePaths:[path]});
  }, path);
  await channel(page.getByRole('tabpanel', {name:'脱敏'}), '打开项目').click();
  const mappings = page.getByRole('region', {name:'映射清单'});
  const filter = mappings.getByRole('searchbox', {name:'搜索映射'});
  const category = mappings.getByLabel('映射类别');
  await category.selectOption('organization');
  await filter.fill('L机构');
  const source = mappings.locator('.mapping').filter({has: channel(page, '柳明川 → 【L机构】')});
  await channel(source, '柳明川的映射操作').click();
  await channel(source, '合并到其他映射').click();
  const dialog = role(page, '合并映射');
  const search = dialog.getByRole('searchbox', {name:'搜索目标映射'});
  assert.equal(await search.evaluate(input => document.activeElement === input), true);
  const candidates = dialog.getByRole('group', {name:'目标映射'});
  assert.deepEqual(await candidates.getByRole('button').evaluateAll(items => items.slice(0, 2).map(item => item.getAttribute('aria-label'))),
    ['柳明川 → 【柳某甲】 99 处', '柳明传 → 【柳某乙】 1 处']);
  assert.equal(await candidates.getByText('文字相近', {exact:true}).count(), 0);
  await dialog.getByText('共 22 项', {exact:true}).waitFor();
  assert.equal(await candidates.evaluate(list => list.clientHeight < list.scrollHeight), true);
  await search.fill('柳明传');
  assert.deepEqual(await candidates.getByRole('button').evaluateAll(items => items.map(item => item.getAttribute('aria-label'))),
    ['柳明传 → 【柳某乙】 1 处', '柳明川 → 【柳某甲】 99 处']);
  await search.fill('L机构');
  await dialog.getByText('没有匹配的映射').waitFor();
  assert.equal(await channel(dialog, '确认合并').isDisabled(), true);
  await search.fill('柳某甲-曾用名1');
  const target = channel(dialog, '柳明川 → 【柳某甲】 99 处');
  await target.waitFor();
  await search.press('ArrowDown');
  await page.keyboard.press('Enter');
  assert.equal(await target.getAttribute('aria-pressed'), 'true');
  const preview = dialog.getByRole('region', {name:'合并映射'});
  await preview.getByLabel('柳明川的代号').selectOption('【柳某甲】');
  await preview.getByText('迁入 3 处 → 【柳某甲】', {exact:true}).waitFor();
  assert.equal(await preview.locator('.impact-entry').count(), 3);
  assert.equal(await output(page).getByText('【L机构】', {exact:true}).count(), 1);
  await channel(preview, '第 1 行 · 定位原文').click();
  await page.locator('#source-text mark[data-item="101"]').waitFor();
  assert.equal(await output(page).getByText('【L机构】', {exact:true}).count(), 2);
  await search.fill('柳明传');
  await channel(dialog, '柳明传 → 【柳某乙】 1 处').click();
  await preview.getByText('迁入 3 处 → 【柳某乙】', {exact:true}).waitFor();
  await search.fill('柳某甲-曾用名1');
  await target.click();
  await preview.getByLabel('柳明川的代号').selectOption('【柳某甲】');
  await channel(preview, '确认合并').click();
  const merged = mappings.locator('.mapping').filter({has:channel(page, '柳明川 → 【柳某甲】')});
  await merged.getByText('102 处', {exact:true}).waitFor();
  assert.equal(await category.inputValue(), 'person');
  assert.equal(await filter.inputValue(), '');
  assert.equal(await channel(merged, '柳明川 → 【柳某甲】').getAttribute('aria-pressed'), 'true');
  assert.equal(await source.count(), 0);
  assert.equal(await output(page).getByText('【L机构】', {exact:true}).count(), 0);
  await channel(mappings, '撤销上次订正').click();
  await output(page).getByText('【L机构】', {exact:true}).first().waitFor();
  assert.equal(await category.inputValue(), 'person');
  assert.equal(await source.count(), 0);

  await page.locator('#source-text mark[data-item="101"]').click();
  await filter.fill('柳');
  await channel(mappings, '查看所属映射').click();
  await source.getByText('3 处', {exact:true}).waitFor();
  assert.equal(await category.inputValue(), 'organization');
  assert.equal(await filter.inputValue(), '柳');
  await page.locator('#source-text mark[data-item="101"]').click();
  await mappings.getByRole('region', {name:'出现位置'}).locator('.occurrence.current').click();
  await channel(mappings, '换映射').click();
  const bind = page.getByRole('region', {name:'换映射'});
  const picker = bind.getByRole('searchbox', {name:'搜索目标映射'});
  await picker.fill('柳某甲-曾用名1');
  await channel(bind, '柳明川 → 【柳某甲】 99 处').click();
  await bind.getByLabel('柳明川的代号').selectOption('【柳某甲】');
  await channel(bind, '改绑所选 1 处').click();
  await merged.getByText('100 处', {exact:true}).waitFor();
  assert.equal(await category.inputValue(), 'person');
  assert.equal(await filter.inputValue(), '柳');
  await category.selectOption('organization');
  await source.getByText('2 处', {exact:true}).waitFor();
});

test('按类别和材料搜索映射，保留原文位置和脱敏输出', async t => {
  const {readProject, writeProject} = require('../build/project-file.cjs');
  const {runWorkspace} = await import('../build/engine/workspace.js');
  const {app, page, directory} = await open(t, {provider:'cpu'});
  let state = {materials:[], groups:{}, activeId:null, undo:null, revision:0};
  for (const [title, text] of [
    ['初次笔录', '姓名：张雷\n姓名：张雪\n单位：张氏商贸有限公司\n联系电话：13800138000'],
    ['补充说明', '被询问人：张雷\n问：你以前叫什么？\n答：我以前叫小雷。\n住址：北京市东城区和平路12号。'],
  ]) {
    state = (await runWorkspace(state, {op:'add', title, text})).state;
    state = (await runWorkspace(state, {op:'scan', materialId:state.activeId})).state;
  }
  state.activeId = '1';
  const {view} = await runWorkspace(state, {op:'view'});
  const alias = view.groups.find(group => group.primary === '张雷').occurrences.find(row => row.original === '小雷');
  const paths = [join(directory, '类别复核.lrproj'), join(directory, '另一个项目.lrproj')];
  for (const path of paths) await writeProject(path, state);
  await app.evaluate(({dialog, BrowserWindow}, paths) => {
    dialog.showOpenDialog = async () => ({canceled:false, filePaths:[paths.shift()]});
    BrowserWindow.getAllWindows()[0].setSize(1000, 700);
  }, paths);
  await channel(page.getByRole('tabpanel', {name:'脱敏'}), '打开项目').click();

  const mappings = page.getByRole('region', {name:'映射清单'});
  const category = mappings.getByLabel('映射类别');
  const scope = mappings.getByLabel('映射材料范围');
  const search = mappings.getByRole('searchbox', {name:'搜索映射'});
  const titles = () => mappings.locator('.mapping-title strong').allTextContents();
  await category.waitFor();
  assert.equal(await category.inputValue(), 'all');
  assert.deepEqual(await mappings.locator('.mapping-filters').evaluate(form => {
    const [query, materials, categories] = [...form.children].map(input => input.getBoundingClientRect());
    return [query.bottom < materials.top, materials.top === categories.top, materials.right < categories.left,
      materials.height === categories.height,
      Math.abs(query.right - categories.right) < 1];
  }), [true,true,true,true,true]);

  const readOutput = () => page.evaluate(() => window.redaction.engine({op:'output', materialId:'1'}));
  const saved = await readOutput();
  assert.match(saved.output, /【张某[^】]+】/u);
  await category.press('Space');
  await page.locator('select:open').waitFor();
  assert.equal(await category.evaluate(select => getComputedStyle(select, '::picker(select)').appearance), 'base-select');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  assert.equal(await category.inputValue(), 'person');
  await search.fill('张');
  assert.deepEqual(await titles(), ['张雷','张雪']);
  const positions = mappings.getByRole('region', {name:'出现位置'});
  const lei = mappings.getByRole('button', {name:/^张雷 →/u});
  await lei.click();
  await positions.getByRole('button', {name:/补充说明.*被询问人/u}).click();
  await page.locator('#source-text mark.selected').filter({hasText:'张雷'}).waitFor();
  await channel(positions, '↑ 上一处').click();
  await page.locator('.material-row[aria-current="page"]').filter({hasText:'初次笔录'}).waitFor();
  await channel(positions, '↓ 下一处').click();
  await page.locator('.material-row[aria-current="page"]').filter({hasText:'补充说明'}).waitFor();
  await positions.getByRole('button', {name:/补充说明.*小雷/u}).click();
  await page.locator('#source-text mark.selected').filter({hasText:'小雷'}).waitFor();
  assert.equal(await category.inputValue(), 'person');
  const opened = await page.evaluate(() => window.redaction.engine({op:'open', materialId:'2'}));
  assert.deepEqual(Object.keys(opened), ['current']);
  assert.equal(opened.current.output, await output(page).textContent());
  await page.evaluate(() => window.redaction.saveProject());
  assert.equal((await readProject(paths[0])).state.activeId, '2');
  const firstMaterial = page.locator('.material-row').filter({hasText:'初次笔录'});
  await channel(page, '编辑原文').click();
  await page.getByRole('textbox', {name:'编辑材料原文'}).fill('尚未应用的修改');
  const discard = role(page, '原文有未应用的修改');
  await firstMaterial.click();
  await discard.getByText('要放弃修改并切换材料吗？').waitFor();
  await page.keyboard.press('Escape');
  await discard.waitFor({state:'hidden'});
  assert.equal(await page.getByRole('textbox', {name:'编辑材料原文'}).inputValue(), '尚未应用的修改');
  await firstMaterial.click();
  await channel(discard, '放弃并切换').click();
  await firstMaterial.and(page.locator('[aria-current="page"]')).waitFor();

  await scope.selectOption('current');
  await search.fill('小雷');
  await mappings.getByText('没有匹配的映射', {exact:true}).waitFor();
  await search.fill(alias.replacement);
  assert.deepEqual(await titles(), []);
  await scope.selectOption('all');
  await lei.waitFor();
  assert.deepEqual(await titles(), ['张雷']);
  await search.fill('张');
  await category.selectOption('organization');
  assert.deepEqual(await titles(), ['张氏商贸有限公司']);
  assert.equal(await positions.count(), 0);
  await category.selectOption('all');
  assert.deepEqual(await titles(), ['张雷','张雪','张氏商贸有限公司']);
  assert.deepEqual(await readOutput(), saved);

  await search.fill('');
  await category.selectOption('contact');
  assert.deepEqual(await titles(), ['13800138000']);
  await add(page, '追加笔录', '姓名：李春');
  await output(page).getByText(/【李某/u).waitFor();
  assert.equal(await category.inputValue(), 'contact');
  const [other] = await Promise.all([app.waitForEvent('window'), viaMenu(app, '打开项目…')]);
  const otherCategory = other.getByLabel('映射类别');
  await otherCategory.waitFor({timeout:10000});
  assert.equal(await otherCategory.inputValue(), 'all');
  assert.equal(await category.inputValue(), 'contact');
});

test('长位置列表可滚动到末尾并跨材料定位，正文仍可联动与复制', async t => {
  const {crossCategoryProject} = require('./mapping-fixture.cjs');
  const {writeProject} = require('../build/project-file.cjs');
  const {app, page, directory} = await open(t, {model:false});
  const state = crossCategoryProject();
  state.materials.push({...state.materials[0], id:'2', title:'补充笔录'});
  state.nextMaterialId = 3;
  const path = join(directory, '长位置列表.lrproj');
  await writeProject(path, state);
  await app.evaluate(({dialog}, path) => {
    dialog.showOpenDialog = async () => ({canceled:false, filePaths:[path]});
  }, path);
  await channel(page.getByRole('tabpanel', {name:'脱敏'}), '打开项目').click();

  await channel(page, '搜索项目').click();
  await page.getByRole('searchbox', {name:'搜索项目'}).fill('柳明川');
  await channel(page, '查找').click();
  const results = page.locator('.project-results');
  await results.getByRole('heading', {name:'合成笔录 102 处'}).waitFor();
  assert.ok(await results.locator('.occurrence').count() < 60);
  await results.evaluate(list => { list.scrollTop = list.scrollHeight; });
  await results.getByRole('button', {name:/第 102 行/u}).click();
  await page.waitForFunction(() => CSS.highlights.has('adjustment-position'));
  await channel(page, '搜索项目').click();
  await page.locator('.material-row[aria-current="page"]').filter({hasText:'补充笔录'}).waitFor();

  await page.locator('#source-text mark[data-item="99"]').click();
  await page.locator('.position-list .occurrence.current').filter({hasText:/补充笔录.*第 99 行/u}).waitFor();
  assert.ok(await page.locator('.position-list .occurrence').count() < 60);
  await channel(page, '↑ 上一处').click();
  await page.locator('.position-list .occurrence.current').filter({hasText:/补充笔录.*第 98 行/u}).waitFor();

  await page.locator('#source-scroll').evaluate(pane => { pane.scrollTop = 250; });
  await page.waitForFunction(() => {
    const source = document.getElementById('source-scroll');
    const output = document.getElementById('output-scroll');
    const firstVisible = pane => [...pane.querySelectorAll('.text-line')].find(row =>
      row.getBoundingClientRect().bottom > pane.getBoundingClientRect().top + 12)?.dataset.lineNumber;
    return output.scrollTop > 0 && Math.abs(Number(firstVisible(source)) - Number(firstVisible(output))) <= 1;
  });
  const selected = await page.locator('#source-text').evaluate(root => {
    root.focus();
    const [first, second] = root.querySelectorAll('.text-line-body');
    const range = document.createRange();
    range.setStart(first.firstChild, 0);
    range.setEnd(second.firstChild, second.firstChild.textContent.length);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    return range.toString();
  });
  assert.match(selected, /柳明川\n/u);
  await page.keyboard.press(process.platform === 'darwin' ? 'Meta+C' : 'Control+C');
  assert.equal(await app.evaluate(({clipboard}) => clipboard.readText()), selected);
});

test('映射内展开和筛选词条，跨材料补位置沿用实际代号', async t => {
  const {writeProject} = require('../build/project-file.cjs');
  const {runWorkspace} = await import('../build/engine/workspace.js');
  const {app, page, directory} = await open(t, {provider:'cpu', model:false});
  let state = {materials:[], groups:{}, activeId:null, undo:null, revision:0};
  for (const [title, text] of [
    ['合成补录', '备注：小宁已提交回执。\n姓名：赵敏\n存档文字张甲。'],
    ['合成笔录', '被询问人：张甲\n问：你以前叫什么？\n答：我以前叫小宁。'],
  ]) {
    state = (await runWorkspace(state, {op:'add', title, text})).state;
    state = (await runWorkspace(state, {op:'scan', materialId:state.activeId})).state;
  }
  const path = join(directory, '别称管理.lrproj');
  await writeProject(path, state);
  await app.evaluate(({dialog}, path) => {
    dialog.showOpenDialog = async () => ({canceled:false, filePaths:[path]});
  }, path);
  await channel(page.getByRole('tabpanel', {name:'脱敏'}), '打开项目').click();
  const mappings = page.getByRole('region', {name:'映射清单'});
  const mapping = mappings.locator('.mapping').filter({has:channel(page, '张甲 → 【张某1】')});
  const main = channel(mapping, '张甲 → 【张某1】');
  await main.click();
  const positions = mappings.getByRole('region', {name:'出现位置'});
  const chevron = channel(mapping, '张甲的词条');
  assert.equal(await chevron.getAttribute('aria-expanded'), 'true');
  const entries = mapping.locator('.mapping-term');
  const term = entries.filter({has:channel(page, '小宁的词条操作')});
  const primary = entries.filter({has:channel(page, '张甲的词条操作')});
  await primary.getByText('★', {exact:true}).waitFor();
  await channel(page, '赵敏 → 【赵某1】').click();
  await term.waitFor({state:'detached'});
  await main.click();
  await term.waitFor();
  await channel(primary, '张甲的词条操作').click();
  await channel(primary, '编辑此词').click();
  const adjustment = page.getByRole('region', {name:'编辑映射'});
  assert.equal(await adjustment.getByLabel('原词', {exact:true}).inputValue(), '张甲');
  assert.equal(await adjustment.getByLabel('代号', {exact:true}).inputValue(), '张某1');
  await channel(adjustment, '取消').click();
  const aliasButton = term.getByRole('button', {name:/小宁.*1 处/});
  await aliasButton.click();
  assert.equal(await positions.locator('.occurrence').count(), 1);
  await positions.locator('.occurrence').click();
  assert.deepEqual(await positions.locator('.occurrence-actions button').allTextContents(), ['改范围', '换映射', '不脱敏']);
  await chevron.click();
  await term.waitFor({state:'detached'});
  assert.equal(await positions.locator('.occurrence').count(), 2);
  await chevron.click();
  await channel(mapping, '张甲的映射操作').click();
  await channel(mapping, '补找未脱敏位置').click();
  const adjust = page.getByRole('region', {name:'补找未脱敏位置'});
  await adjust.getByText('0 / 2 处').waitFor();
  await channel(adjust, '取消').click();
  await channel(term, '小宁的词条操作').click();
  await channel(term, '补找未脱敏位置').click();
  await channel(adjust, '全部纳入').click();
  const locate = channel(adjust, '第 1 行 · 定位原文');
  await adjust.locator('summary.impact-title').click();
  await locate.waitFor();
  assert.deepEqual(await adjust.locator('.impact-entry dd').allTextContents(), ['小宁', '【张某1-曾用名1】']);
  await locate.click();
  await page.locator('#source-text').getByText(/已提交回执/u).waitFor();
  assert.equal(await channel(page, '导出 TXT').isDisabled(), true);
  assert.equal(await channel(page, '复制文本').isDisabled(), true);
  await page.locator('.material-row').filter({hasText:'合成笔录'}).click();
  assert.equal(await channel(page, '导出 TXT').isEnabled(), true);
  await page.locator('.material-row').filter({hasText:'合成补录'}).click();
  assert.equal(await channel(page, '导出 TXT').isDisabled(), true);
  await channel(adjust, '保存').click();
  await term.getByText('2 处', {exact:true}).waitFor();
  await output(page).getByText('【张某1-曾用名1】', {exact:true}).waitFor();
  assert.equal(await channel(page, '导出 TXT').isEnabled(), true);

  await channel(term, '小宁的词条操作').click();
  await channel(term, '拆出或改绑').click();
  const transfer = page.getByRole('region', {name:'拆出或改绑'});
  await channel(transfer, '赵敏 → 【赵某1】 1 处').click();
  await transfer.getByRole('checkbox', {name:/选择合成笔录.*小宁/u}).uncheck();
  await channel(transfer, '改绑所选 1 处').click();
  await main.click();
  await term.getByText('1 处', {exact:true}).waitFor();
  await output(page).getByText('【赵某1-曾用名1】', {exact:true}).waitFor();
  await channel(term, '小宁的词条操作').click();
  await channel(term, '取消此词脱敏').click();
  await channel(page.getByRole('region', {name:'取消此词脱敏'}), '移出所选 1 处').click();
  await channel(positions, '＋ 归并其他词').waitFor();
  assert.equal(await term.count(), 0);
});

async function openMappingEditProject(t, {sameWord = false, repeated = false, rangeConflict = false, background = false} = {}) {
  const {writeProject} = require('../build/project-file.cjs');
  const {runWorkspace} = await import('../build/engine/workspace.js');
  const project = await open(t, {provider:'cpu', model:background, mode:background ? 'hold' : 'ok'});
  const {app, page, directory} = project;
  const state = {materials:[], groups:{}, activeId:null, undo:null, revision:0};
  const run = request => runWorkspace(state, request);
  const addFixture = async (title, text) => {
    await run({op:'add', title, text});
    await run({op:'scan', materialId:state.activeId});
  };
  await addFixture('原笔录', repeated ? '备注：子申博元到场。\n复核：子申博元已签收。' : '备注：子申博元到场。');
  const old = await run({op:'search', text:'子申博元'});
  await run({op:'apply', change:{mode:'create', type:'person', code:'人员4', positions:old}});
  if (rangeConflict) {
    const positions = await run({op:'search', text:'到场'});
    await run({op:'apply', change:{mode:'create', type:'person', code:'邻接1', positions}});
  }
  await addFixture('补充笔录', '核对申博元的材料。\n请申博元签收。');
  if (sameWord) {
    const name = rangeConflict ? '申博元到场' : '申博元';
    await addFixture('已有同名材料', `报名人：${name}。`);
    const positions = await run({op:'search', text:name, materialId:state.activeId});
    await run({op:'apply', change:{mode:'create', type:'person', code:'申某1', positions}});
  }
  state.activeId = '1';
  const path = join(directory, '映射编辑.lrproj');
  await writeProject(path, state);
  await app.evaluate(({dialog}, path) => {
    dialog.showOpenDialog = async () => ({canceled:false, filePaths:[path]});
  }, path);
  await channel(page.getByRole('tabpanel', {name:'脱敏'}), '打开项目').click();
  const mappings = page.getByRole('region', {name:'映射清单'});
  const original = channel(mappings, '子申博元 → 【人员4】');
  await original.waitFor();
  return {...project, original, mappings, editor:page.getByRole('region', {name:'编辑映射'})};
}

test('后台识别刷新后保留手动取消的范围和已勾选的补录', async t => {
  const project = await openMappingEditProject(t, {background:true, repeated:true});
  const {page, original, editor, behavior} = project;
  await add(page, '待识别笔录', '经确认，工作人员已经核对清单并按通知完成交接。\n联系电话：13800138000');
  await waitForOp(project, 'predict:cpu');
  await original.dblclick();
  await editor.getByLabel('原词', {exact:true}).fill('申博元');
  const ranges = editor.locator('.mapping-edit-row input');
  await ranges.last().uncheck();
  const extra = editor.getByRole('region', {name:'未脱敏同词'});
  await channel(extra, '全部纳入').click();
  await extra.getByText('2 / 2 处').waitFor();
  await writeFile(behavior, 'ok');
  await output(page).getByText(/【电话/u).first().waitFor();
  await extra.getByText('2 / 2 处').waitFor();
  assert.equal(await ranges.last().isChecked(), false);
  await channel(editor, '保存').click();
  await page.locator('#redact-panel').getByText('已应用订正').waitFor();
  await page.locator('.material-row').filter({hasText:'原笔录'}).click();
  assert.match(await output(page).innerText(), /子【人员4】到场.*子?【人员4】已签收/su);
  assert.match(await output(page).innerText(), /复核：【人员4】已签收/u);
  await page.locator('.material-row').filter({hasText:'补充笔录'}).click();
  assert.equal(await output(page).getByText('【人员4】', {exact:true}).count(), 2);
});

test('范围冲突选择另一目标后，后台刷新和保存均沿用该目标', async t => {
  const project = await openMappingEditProject(t, {sameWord:true, rangeConflict:true, background:true});
  const {page, original, editor, behavior} = project;
  await add(page, '待识别笔录', '经确认，工作人员已经核对清单并按通知完成交接。\n联系电话：13800138000');
  await waitForOp(project, 'predict:cpu');
  await original.dblclick();
  await editor.getByLabel('原词', {exact:true}).fill('申博元到场');
  const defaultTarget = editor.getByRole('radio', {name:'直接并入【申某1】'});
  assert.equal(await defaultTarget.isChecked(), true);
  await editor.locator('.mapping-edit-row input').check();
  const choose = channel(editor, '仅改绑所选位置');
  await choose.waitFor();
  assert.equal(await defaultTarget.isVisible(), false);
  await choose.click();
  await editor.getByText('并入【邻接1】', {exact:true}).waitFor();
  assert.equal(await defaultTarget.count(), 0);
  await writeFile(behavior, 'ok');
  await output(page).getByText(/【电话/u).first().waitFor();
  await channel(editor, '确认改绑').click();
  await page.locator('#redact-panel').getByText('已应用订正').waitFor();
  await page.locator('.material-row').filter({hasText:'原笔录'}).click();
  await output(page).getByText('【邻接1】', {exact:true}).waitFor();
  assert.equal(await output(page).getByText('【申某1】', {exact:true}).count(), 0);
});

test('统一编辑自动勾选原位置，采纳还原代号，并原子撤销跨材料纳入', async t => {
  const {page, original, editor} = await openMappingEditProject(t);
  await original.dblclick();
  const raw = editor.getByLabel('原词', {exact:true});
  const code = editor.getByLabel('代号', {exact:true});
  await raw.fill('申博元');
  await editor.locator('.mapping-edit-row input:checked').waitFor();
  assert.equal(await code.inputValue(), '人员4');
  await channel(editor, '改用【申某1】').click();
  assert.equal(await code.inputValue(), '申某1');
  await channel(editor, '还原【人员4】').click();
  await channel(editor, '关闭代号建议').click();
  await code.fill('自定义代号');
  assert.equal(await channel(editor, '改用【申某1】').count(), 0);
  const extra = editor.getByRole('region', {name:'未脱敏同词'});
  await extra.getByText('0 / 2 处').waitFor();
  await channel(extra, '全部纳入').click();
  await extra.getByText('2 / 2 处').waitFor();
  await channel(extra, '查看 ▾').click();
  await extra.getByLabel('未脱敏同词范围').selectOption('current');
  await extra.getByText('本份材料没有同词位置').waitFor();
  await extra.getByLabel('未脱敏同词范围').selectOption('all');
  await extra.getByRole('checkbox').last().uncheck();
  await extra.getByText('1 / 2 处').waitFor();
  await channel(extra, '定位 ↗').first().click();
  await page.locator('#source-text').getByText(/核对申博元的材料/u).waitFor();
  await editor.waitFor();
  await channel(extra, '关闭未脱敏同词').click();
  await extra.waitFor({state:'detached'});
  assert.doesNotMatch(await editor.locator('.apply-bar').textContent(), /纳入/u);
  await code.fill('另一个手改代号');
  assert.equal(await extra.count(), 0);
  await raw.fill('子申博元');
  await raw.fill('申博元');
  await channel(editor, '改用【申某1】').click();
  await extra.getByText('0 / 2 处').waitFor();
  await channel(extra, '全部纳入').click();
  const impact = editor.locator('summary.impact-title');
  await impact.waitFor();
  assert.match(await impact.innerText(), /2 份 · 3 处/u);
  assert.equal(await editor.locator('.impact-entry').first().isVisible(), false);
  await impact.click();
  await editor.locator('.impact-entry').nth(2).waitFor();
  const entries = editor.getByRole('region', {name:'影响明细'});
  assert.equal(await entries.evaluate(region => {
    region.scrollTop = region.scrollHeight;
    return region.clientHeight <= 220 && region.scrollTop > 0;
  }), true);
  await impact.click();
  assert.equal(await editor.locator('.impact-entry').first().isVisible(), false);
  await channel(editor, '保存').click();
  await output(page).getByText('【申某1】', {exact:true}).last().waitFor();
  assert.equal(await output(page).getByText('【申某1】', {exact:true}).count(), 2);
  await channel(page.locator('.notice'), '撤销').click();
  await original.waitFor();
  assert.match(await output(page).innerText(), /核对申博元的材料/u);
  assert.equal(await output(page).getByText('【申某1】', {exact:true}).count(), 0);
  await page.locator('.material-row').filter({hasText:'原笔录'}).click();
  await output(page).getByText('【人员4】', {exact:true}).waitFor();
});

test('新原词已有映射可默认并入，也可独立保存原代号', async t => {
  const {page, original, editor, mappings} = await openMappingEditProject(t, {sameWord:true});
  const edit = async () => {
    await original.dblclick();
    await editor.getByLabel('原词', {exact:true}).fill('申博元');
    await editor.locator('.mapping-edit-row input:checked').waitFor();
    assert.ok(await editor.getByRole('radio', {name:'直接并入【申某1】'}).isChecked());
  };
  await edit();
  assert.equal(await editor.getByLabel('代号', {exact:true}).count(), 0);
  await channel(editor, '全部纳入').click();
  await channel(editor, '保存').click();
  const target = mappings.locator('.mapping').filter({has:channel(page, '申博元 → 【申某1】')});
  await target.getByText('4 处', {exact:true}).waitFor();
  assert.equal(await original.count(), 0);
  await channel(page.locator('.notice'), '撤销').click();
  await edit();
  await editor.getByRole('radio', {name:'作为独立映射保留'}).click();
  assert.equal(await editor.getByLabel('代号', {exact:true}).inputValue(), '人员4');
  await channel(editor, '改用【申某2】').waitFor();
  await channel(editor, '保存').click();
  await channel(mappings, '申博元 → 【人员4】').waitFor();
  await target.getByText('1 处', {exact:true}).waitFor();
});

test('正文子串一步改范围，活动位置不脱敏可由顶部撤销', async t => {
  const {page, original, editor, mappings} = await openMappingEditProject(t, {repeated:true});
  const marks = page.locator('#source-text mark');
  await marks.first().click();
  await channel(page, '改这处').waitFor();
  await channel(page, '改映射').waitFor();
  await channel(page, '保留原文').waitFor();
  await marks.first().evaluate(mark => {
    const range = document.createRange();
    const node = mark.firstChild;
    range.setStart(node, 1);
    range.setEnd(node, node.textContent.length);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  });
  await channel(page, '将『子申博元』改为『申博元』').click();
  await channel(role(page, '也修正其他同词位置？'), '只改这处').click();
  await marks.filter({hasText:/^申博元$/u}).waitFor();
  assert.equal(await editor.count(), 0);
  await channel(page.locator('.notice'), '撤销').click();
  await original.click();
  const positions = mappings.getByRole('region', {name:'出现位置'});
  await positions.locator('.occurrence').last().click();
  assert.equal(await positions.locator('.occurrence-actions').count(), 1);
  await channel(positions, '不脱敏').click();
  await channel(page.locator('.notice'), '撤销').waitFor();
  assert.equal(await output(page).getByText('【人员4】', {exact:true}).count(), 1);
  await channel(page.locator('.notice'), '撤销').click();
  await output(page).getByText('【人员4】', {exact:true}).last().waitFor();
  assert.equal(await output(page).getByText('【人员4】', {exact:true}).count(), 2);
});

test('移除最后一份材料后可以搜索、修改、保存、恢复和删除零位置映射', async t => {
  const project = await open(t, {provider:'cpu'});
  const {app, page, directory} = project;
  await add(page, '初次笔录', '被询问人：张甲\n问：你以前叫什么？\n答：我以前叫小宁。');
  await output(page).getByText('【张某1-曾用名1】', {exact:true}).waitFor();
  const review = page.getByRole('region', {name:'映射清单'});
  const scope = review.getByLabel('映射材料范围');
  await scope.selectOption('current');
  await channel(page, '初次笔录的材料操作').click();
  await channel(page, '移除材料').click();
  const removal = role(page, '移除材料');
  assert.deepEqual(await removal.locator('p').allTextContents(), ['从项目中移除「初次笔录」？']);
  assert.equal(await removal.getByRole('combobox').count(), 0);
  await channel(removal, '确认移除').click();
  const group = review.locator('.mapping').filter({has:channel(page, '张甲 → 【张某1】')});
  await group.getByText('0 处', {exact:true}).waitFor();
  assert.equal(await scope.inputValue(), 'all');
  assert.match(await (await app.browserWindow(page)).evaluate(window => window.getTitle()), /\*/u);
  await review.getByRole('searchbox', {name:'搜索映射'}).fill('张甲');
  assert.equal(await channel(group, '张甲的词条').count(), 0);
  await channel(group, '编辑').click();
  const adjust = page.getByRole('region', {name:'编辑映射'});
  await adjust.getByLabel('代号', {exact:true}).fill('当事人甲');
  await channel(adjust, '保存').click();
  await channel(review, '张甲 → 【当事人甲】').waitFor();
  await app.evaluate(({dialog}, path) => {
    dialog.showOpenDialog = async () => ({canceled:false, filePaths:[path]});
  }, directory);
  await viaMenu(app, '保存项目');
  const save = role(page, '保存项目');
  await save.getByLabel('文件名').fill('合成恢复项目');
  await channel(save, '更改…').click();
  await save.getByText(directory, {exact:true}).waitFor();
  await channel(save, '保存').click();
  await page.locator('#redact-panel').getByText('项目已保存', {exact:true}).waitFor();
  await project.close();

  const reopen = await open(t, {provider:'cpu', model:false});
  const path = join(directory, '合成恢复项目.lrproj');
  const txt = join(directory, '恢复文本.txt');
  await reopen.app.evaluate(({dialog}, {path, txt}) => {
    dialog.showOpenDialog = async () => ({canceled:false, filePaths:[path]});
    dialog.showSaveDialog = async () => ({canceled:false, filePath:txt});
  }, {path, txt});
  await channel(reopen.page.getByRole('tabpanel', {name:'脱敏'}), '打开项目').click();
  const reopenedReview = reopen.page.getByRole('region', {name:'映射清单'});
  const savedMapping = channel(reopenedReview, '张甲 → 【当事人甲】');
  await savedMapping.waitFor();
  await reopen.page.getByRole('tab', {name:'恢复'}).click();
  const restore = reopen.page.getByRole('tabpanel', {name:'恢复'});
  const aliasCode = '【张某1-曾用名1】';
  await restore.getByRole('textbox', {name:'待恢复文本'}).fill(`【当事人甲】与${aliasCode}\n这里再见${aliasCode}`);
  await channel(restore, '完成').click();
  const mappings = restore.getByRole('region', {name:'恢复映射清单'});
  assert.equal(await mappings.locator('.restore-mapping').count(), 2);
  await channel(mappings, '未匹配 2').click();
  assert.equal(await mappings.locator('.restore-mapping').count(), 1);
  await mappings.locator('.restore-mapping').click();
  await channel(mappings, '第 2 行 · 第 2 处').click();
  assert.equal(await restore.locator('[data-restore-text="output"] mark.selected').textContent(), aliasCode);
  await channel(restore, '导出 TXT').click();
  await restore.getByText('已导出 TXT', {exact:true}).waitFor();
  assert.equal(await readFile(txt, 'utf8'), `张甲与${aliasCode}\n这里再见${aliasCode}`);

  await reopen.page.getByRole('tab', {name:'脱敏'}).click();
  await channel(reopenedReview, '张甲的映射操作').click();
  await channel(reopenedReview, '取消脱敏').click();
  await channel(role(reopen.page, '取消脱敏'), '确认').click();
  await savedMapping.waitFor({state:'detached'});
  await channel(reopenedReview, '撤销上次订正').click();
  await savedMapping.waitFor();
});

test('各类 Windows 模态框的遮罩避开顶栏，仍拦截窗口内容点击', {skip: process.platform !== 'win32'}, async t => {
  const project = await open(t);
  const settings = await settingsWindow(project, 'habits');
  for (const page of [project.page, settings]) {
    await page.locator('.title-bar').waitFor();
    const dialogs = await page.evaluate(() => {
      const header = document.querySelector('.title-bar');
      const overlay = navigator.windowControlsOverlay;
      const nativeHeight = overlay?.visible ? overlay.getTitlebarAreaRect().height : null;
      const probe = document.createElement('button');
      probe.style.cssText = 'position:fixed;left:2px;top:55px;z-index:10000';
      document.body.append(probe);
      const baseline = document.elementFromPoint(5, 60) === probe;
      const results = [...document.querySelectorAll('dialog')].map(dialog => {
        dialog.showModal();
        const observed = {
          top: parseFloat(getComputedStyle(dialog, '::backdrop').top),
          height: header.getBoundingClientRect().height,
          modal: dialog.matches(':modal'),
          blocked: document.elementFromPoint(5, 60) !== probe,
        };
        dialog.close();
        return observed;
      });
      probe.remove();
      return { baseline, nativeHeight, results };
    });
    assert.ok(dialogs.baseline);
    assert.equal(dialogs.nativeHeight, 36);
    assert.ok(dialogs.results.length >= 2);
    for (const dialog of dialogs.results) {
      assert.equal(dialog.top, dialog.height);
      assert.ok(dialog.modal && dialog.blocked);
    }
  }
});

test('设置窗未修改直接关闭，且两个窗口均拦截意外导航和新窗口', async t => {
  const project = await open(t);
  const settings = await settingsWindow(project, 'habits');
  for (const page of [project.page, settings]) {
    await page.locator('.title-bar').waitFor();
    const url = page.url();
    assert.equal(await page.evaluate(() => {
      const opened = window.open('about:blank');
      location.assign('file:///unexpected.txt');
      return opened === null;
    }), true);
    assert.equal(await page.evaluate(() => location.href), url);
  }
  const window = await project.app.browserWindow(settings);
  const [, prompts] = await Promise.all([settings.waitForEvent('close'), window.evaluate(window => {
    const contents = window.webContents;
    const send = contents.send;
    let prompts = 0;
    contents.send = function (channel, ...args) {
      if (channel === 'redaction:confirm-close') prompts++;
      return send.call(this, channel, ...args);
    };
    window.close();
    return prompts;
  })]);
  assert.equal(prompts, 0);
});

test('重新加载崩溃的工作区恢复材料并写入诊断，退出保存最后一次窗口尺寸', async t => {
  const project = await open(t, {provider: 'cpu'});
  const {app, page, directory, settings} = project;
  await settingsWindow(project, 'habits');
  await app.evaluate(async ({BrowserWindow, dialog}) => {
    dialog.showMessageBox = async () => ({response: 1});
    const window = BrowserWindow.getAllWindows().find(window => window.webContents.getURL().includes('settings=1'));
    const closed = new Promise(resolve => window.once('closed', resolve));
    window.webContents.forcefullyCrashRenderer();
    await closed;
  });
  await add(page, '用于恢复的材料');
  await output(page).getByText(/【电话/u).first().waitFor();
  await app.evaluate(async ({BrowserWindow, dialog}) => {
    dialog.showMessageBox = async () => ({response: 0});
    const contents = BrowserWindow.getAllWindows()[0].webContents;
    const reloaded = new Promise(resolve => contents.once('did-finish-load', resolve));
    contents.forcefullyCrashRenderer();
    await reloaded;
  });
  // Playwright marks the original Page as crashed even after Electron reloads its contents.
  for (let attempt = 0; ; attempt++) {
    const recovered = await app.evaluate(({BrowserWindow}) =>
      BrowserWindow.getAllWindows()[0].webContents.executeJavaScript(
        "document.body.textContent.includes('用于恢复的材料')",
      ));
    if (recovered) break;
    assert.ok(attempt < 100, '未恢复崩溃前的项目视图');
    await new Promise(resolve => setTimeout(resolve, 35));
  }
  const {width, height} = await app.evaluate(({BrowserWindow, app}) => {
    const window = BrowserWindow.getAllWindows()[0];
    const [width, height] = window.getSize();
    window.setSize(width - 5, height - 5);
    const [targetWidth, targetHeight] = window.getSize();
    window.webContents.ipc.once('redaction:close', () => app.quit());
    return {width: targetWidth, height: targetHeight};
  });
  const closed = app.waitForEvent('close');
  await app.evaluate(({BrowserWindow}) =>
    BrowserWindow.getAllWindows()[0].webContents.executeJavaScript('window.redaction.closeWorkspace(true)'),
  ).catch(() => {});
  await closed;
  const layout = JSON.parse(await readFile(settings, 'utf8')).usage.window;
  assert.deepEqual([layout.width, layout.height], [width, height]);
  const diagnostics = await readFile(join(directory, 'diagnostics.jsonl'), 'utf8');
  assert.match(diagnostics, /"stage":"renderer-exit","window":"workspace"/);
  assert.match(diagnostics, /"stage":"renderer-exit","window":"settings"/);
});

test('导入按路径跳过大 DOCX 图片，可取消后重新打开，伪 TXT 提示纯文本格式', async t => {
  const {makeDocx} = require('./docx-fixture.cjs');
  const {app, page, directory} = await open(t);
  const path = join(directory, '扫描卷宗.docx');
  await writeFile(path, await makeDocx('<w:p><w:r><w:t>扫描卷宗正文。</w:t></w:r></w:p>', {mediaBytes: 32 * 1024 * 1024}));
  const choose = file => app.evaluate(({dialog}, path) => {
    dialog.showOpenDialog = async () => ({canceled: false, filePaths: [path]});
  }, file);
  await choose(path);
  const cancelled = await page.evaluate(async () => {
    const unsubscribe = window.redaction.onWordExtracting(() => {
      unsubscribe();
      window.redaction.cancelWordImport();
    });
    return window.redaction.open();
  });
  assert.equal(cancelled, null);

  await channel(page, '添加文本材料').first().click();
  const importer = role(page, '添加文本材料');
  await channel(importer, '打开文件').click();
  await importer.getByRole('textbox', {name: '正文预览'}).waitFor();
  assert.equal(await importer.locator('textarea').inputValue(), '扫描卷宗正文。');
  const disguised = join(directory, '不是正文.txt');
  await writeFile(disguised, '%PDF-1.7');
  await choose(disguised);
  await channel(importer, '更换文件').click();
  await importer.getByRole('alert').getByText(/此文件不是纯文本/u).waitFor();
  assert.equal(await importer.locator('textarea').inputValue(), '扫描卷宗正文。');
});

test('大 TXT 预览只展示节选，确认添加仍保留完整材料', async t => {
  const {app, page, directory} = await open(t, {provider: 'cpu'});
  const original = '甲'.repeat(310000) + '\n正文末尾。';
  const path = join(directory, '长材料.txt');
  await writeFile(path, original);
  await app.evaluate(({dialog}, path) => {
    dialog.showOpenDialog = async () => ({canceled: false, filePaths: [path]});
  }, path);
  await channel(page, '添加文本材料').first().click();
  const importer = role(page, '添加文本材料');
  await channel(importer, '打开文件').click();
  await importer.getByText(/310,006 字.*节选/u).waitFor();
  assert.equal((await importer.locator('textarea').inputValue()).length, 20000);
  await channel(importer, '添加并识别').click();
  await page.locator('#source-text').getByText('正文末尾。', {exact: true}).waitFor();
  assert.equal(await page.evaluate(async () => (await window.redaction.engine({op: 'view'})).view.current.text.length), original.length);
});

test('从桌面打开异常压缩项目会提示重新选择，随后可以继续工作', async t => {
  const {suspiciousArchive} = require('./project-archive-fixture.cjs');
  const {app, page, directory} = await open(t, {provider: 'cpu'});
  const path = join(directory, '异常项目.lrproj');
  await writeFile(path, await suspiciousArchive('entries'));
  await app.evaluate(({dialog}, path) => {
    dialog.showOpenDialog = async () => ({canceled: false, filePaths: [path]});
  }, path);
  await channel(page, '打开项目').click();
  await page.locator('#redact-panel').getByText(/项目文件的压缩结构异常/u).waitFor();
  await add(page, '重试后可添加材料');
  await page.locator('#source-text').getByText('备注：材料已核对。').waitFor();
});

test('DecisionDialog 保留连续触发的两个确认，Preload 退订只移除对应监听器', async t => {
  const {app, page} = await open(t);
  await page.getByRole('heading', {name: '法律文档脱敏'}).waitFor();
  await page.evaluate(() => {
    const calls = [];
    const remove = window.redaction.onViewSaveFailed(() => calls.push('removed'));
    window.redaction.onViewSaveFailed(() => calls.push('kept'));
    remove();
    remove();
    window.testViewWarningCalls = calls;
  });
  await app.evaluate(({BrowserWindow}) => {
    const contents = BrowserWindow.getAllWindows()[0].webContents;
    contents.send('redaction:view-save-failed');
    contents.send('redaction:view-save-failed');
  });
  const confirmation = role(page, '无法保存视图设置。');
  await confirmation.waitFor();
  await page.waitForFunction(() => window.testViewWarningCalls.length >= 2);
  assert.deepEqual(await page.evaluate(() => window.testViewWarningCalls), ['kept', 'kept']);
  // Waiting for the close event prevents the second click from hitting the first dialog.
  await confirmation.evaluate(dialog => {
    window.nextWarning = new Promise(resolve => dialog.addEventListener('close', resolve, { once: true }));
  });
  await channel(confirmation, '知道了').click();
  await page.evaluate(() => window.nextWarning.then(() => undefined));
  await confirmation.waitFor();
  await channel(confirmation, '知道了').click();
  await confirmation.waitFor({state: 'hidden'});
});
