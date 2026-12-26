/**
 * 四轮浏览器回归（独立模块，由 story-e2e.mjs 入口复用）
 *
 * 覆盖第三迭代玩家路径：
 *  - /api/story/appearances 接口契约（角色出场任务、分页、章节、保守错误/限定 POST）
 *  - 角色出场列表与精确跳读（AppearanceList：按目录顺序、跨页/跨章、限定范围隔离、移动键盘）
 *  - 进度管理面板（ProgressManager：筛选/多选/批量标记预览/仅本次撤销/批量撤销/限定隔离）
 *  - 前置数据包（story/prerequisites/<release>.json）与保守前置建议：
 *      AND 并集、OR 分支交集、同名 OR 分支按 ID 区分、unknown 停止不猜测、缺包/坏包手选
 *  - 移动端（390px）键盘导航、焦点/触控/无横向溢出
 *
 * 模块不直接读写仓库源码；使用 story-e2e.mjs 传入的 ctx（browser/baseUrl/helpers）。
 * 全部真实数据断言只在 ctx.storyApiIsReal 时启用；默认用真实 API + /tmp 发布根/前置包。
 */

const R4_RELEASE_RE = /^[A-Za-z0-9_-]+$/
const R4_PROGRESS_KEY = 'ffxiv.progress.v1'
const R4_QUEST = 65637
const R4_INCOMPLETE_QUEST = 65638
const R4_SAME_NAME_BRANCH_QUEST = 65564
const R4_SAME_NAME_BRANCH_IDS = [65621, 65659, 65660]
const R4_UNKNOWN_QUEST = 68779

function r4StageEnabled(name) {
  const raw = String(process.env.E2E_ROUND4_STAGES || '').trim()
  if (!raw) return true
  return raw
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean)
    .includes(name)
}

function r4FulfillJson(route, body, status = 200) {
  return route.fulfill({
    status,
    contentType: 'application/json; charset=utf-8',
    body: JSON.stringify(body),
  })
}

function r4ProgressValue(enabled, byRelease) {
  return JSON.stringify({ version: 1, enabled: enabled === true, byRelease: byRelease || {} })
}

function foldR4Name(raw) {
  return String(raw || '')
    .trim()
    .replace(/\s+/g, ' ')
    .toLowerCase()
}

async function postR4Json(ctx, pathname, params, body, options = {}) {
  const url = new URL(String(pathname || '').replace(/^\//, ''), ctx.baseUrl)
  for (const [key, value] of Object.entries(params || {})) {
    if (value !== undefined && value !== null && value !== '') url.searchParams.set(key, String(value))
  }
  const headers = { accept: 'application/json' }
  if (options.contentType !== null) headers['content-type'] = options.contentType || 'application/json'
  if (options.headers && typeof options.headers === 'object') Object.assign(headers, options.headers)
  const raw = options.rawBody !== undefined ? options.rawBody : JSON.stringify(body)
  const response = await fetch(url.toString(), {
    method: options.method || 'POST',
    headers,
    ...(raw !== undefined ? { body: raw } : {}),
    signal: AbortSignal.timeout(20000),
  })
  let json = null
  try {
    json = await response.json()
  } catch {
    json = null
  }
  return { status: response.status, ok: response.ok, body: json, headers: response.headers, url: url.toString() }
}

function isR4AppearancesResponse(response) {
  try {
    return new URL(response.url()).pathname === '/api/story/appearances'
  } catch {
    return false
  }
}

function r4RequestPath(raw) {
  try {
    return new URL(raw).pathname
  } catch {
    return ''
  }
}

function r4RequestQuery(entry) {
  try {
    return new URL(entry.url).searchParams
  } catch {
    return new URLSearchParams()
  }
}

function r4PostBody(entry) {
  try {
    return JSON.parse(entry.postData || 'null')
  } catch {
    return null
  }
}

function r4Requests(ctx, info, pathname, method = null) {
  return info.requestLog.filter(
    (entry) => r4RequestPath(entry.url) === pathname && (!method || entry.method === method),
  )
}

/**
 * 计算保守必经前置闭包（纯 ID；与实现契约一致，用于测试期望值推导）：
 *  - unknown 或缺条目：停止，不采用其已知 all/any 部分，并标记 unknown；
 *  - all：并集（直接前置自身 + 递归闭包）；
 *  - any：每个分支 `{branch} ∪ 闭包(branch)` 后取交集；同名分支也按 ID 区分；
 *  - 环：visiting 栈遇环停止（不重复计入）；
 *  - 结果扣除已选任务与已完成任务，按目录顺序返回。
 */
function computeConservativePrereqs(questsMap, selectedIds, { completed = [], catalogOrder = [] } = {}) {
  const completedSet = new Set(completed)
  function closure(qid, visiting) {
    if (visiting.has(qid)) return { ids: new Set(), unknown: false, cycle: true }
    const entry = questsMap.get(String(qid))
    if (!entry) return { ids: new Set(), unknown: true, cycle: false }
    if (entry.unknown === true) return { ids: new Set(), unknown: true, cycle: false }
    const nextVisiting = new Set(visiting)
    nextVisiting.add(qid)
    const all = Array.isArray(entry.all) ? entry.all : []
    const any = Array.isArray(entry.any) ? entry.any : []
    if (all.length > 0) {
      const ids = new Set()
      let unknown = false
      let cycle = false
      for (const p of all) {
        ids.add(p)
        const result = closure(p, nextVisiting)
        for (const id of result.ids) ids.add(id)
        unknown = unknown || result.unknown
        cycle = cycle || result.cycle
      }
      return { ids, unknown, cycle }
    }
    if (any.length > 0) {
      let intersection = null
      let unknown = false
      let cycle = false
      for (const branch of any) {
        const result = closure(branch, nextVisiting)
        const branchSet = new Set([branch, ...result.ids])
        unknown = unknown || result.unknown
        cycle = cycle || result.cycle
        if (intersection === null) intersection = branchSet
        else intersection = new Set([...intersection].filter((id) => branchSet.has(id)))
      }
      return { ids: intersection || new Set(), unknown, cycle }
    }
    return { ids: new Set(), unknown: false, cycle: false }
  }
  const ids = new Set()
  let unknown = false
  let cycle = false
  for (const selected of selectedIds) {
    const result = closure(selected, new Set())
    for (const id of result.ids) ids.add(id)
    unknown = unknown || result.unknown
    cycle = cycle || result.cycle
  }
  for (const selected of selectedIds) ids.delete(selected)
  for (const done of completedSet) ids.delete(done)
  const ordered = catalogOrder.filter((id) => ids.has(id))
  return { ids: ordered, unknown, cycle }
}

async function loadRound4Fixture(ctx) {
  const manifestResp = await ctx.fetchStoryJson('story/manifest.json')
  if (
    manifestResp.status !== 200 ||
    !manifestResp.body ||
    !R4_RELEASE_RE.test(String(manifestResp.body.release || ''))
  ) {
    throw new Error(`四轮：无法读取 story manifest（HTTP ${manifestResp.status}）`)
  }
  const release = manifestResp.body.release
  const version = manifestResp.body.version
  const catalogResp = await ctx.fetchStoryJson(`story/${release}/catalog.json`)
  const catalog = catalogResp.body
  const questById = new Map()
  const catalogOrder = []
  const chapterById = new Map()
  for (const chapter of catalog?.chapters || []) {
    chapterById.set(chapter.id, chapter)
    for (const quest of chapter.quests || []) {
      questById.set(quest.id, {
        ...quest,
        chapterId: chapter.id,
        chapterTitle: chapter.title || '',
      })
      catalogOrder.push(quest.id)
    }
  }
  const prereqResp = await ctx.fetchStoryJson(`story/prerequisites/${release}.json`)
  const completedQuest = questById.get(R4_QUEST) || {
    id: R4_QUEST,
    name: '如何加入双剑师行会',
    chapterId: 69,
    chapterTitle: '双剑师任务',
  }
  const incompleteQuest = questById.get(R4_INCOMPLETE_QUEST) || {
    id: R4_INCOMPLETE_QUEST,
    name: '悄然声息的双剑师',
    chapterId: 69,
    chapterTitle: '双剑师任务',
  }
  return {
    release,
    version,
    catalog,
    chapterById,
    questById,
    catalogOrder,
    completedQuest,
    incompleteQuest,
    prereqStatus: prereqResp.status,
    prereqBody: prereqResp.body,
    chapter69: chapterById.get(69) || { id: 69, title: '双剑师任务' },
  }
}

/* ========================================================================== */
/* 四轮接口：/api/story/appearances                                           */
/* ========================================================================== */

async function runRound4AppearancesApi(ctx, fixture) {
  console.log('\n  ── 四轮接口：/api/story/appearances GET/POST 契约、分页/章节/错误与真实数值 ──')
  const { release, version, catalogOrder } = fixture
  const getApp = (params) => ctx.fetchStoryJson(ctx.APPEARANCES_PATH, params)
  const postApp = (params, questIds) => postR4Json(ctx, ctx.APPEARANCES_PATH, params, { release, questIds })
  const checkEnvelope = (res, label, expect = {}) => {
    ctx.check(
      res.status === 200 &&
        res.body &&
        R4_RELEASE_RE.test(String(res.body.release || '')) &&
        res.body.version === version,
      `${label}：200 且 release/version 匹配`,
      JSON.stringify({ status: res.status, release: res.body?.release, version: res.body?.version }),
    )
    const items = res.body?.items
    ctx.check(
      Array.isArray(items) &&
        items.length <= 20 &&
        items.every(
          (item) =>
            item &&
            Number.isSafeInteger(item.questId) &&
            item.questId > 0 &&
            typeof item.questName === 'string' &&
            Number.isSafeInteger(item.chapterId) &&
            typeof item.chapterTitle === 'string' &&
            Number.isInteger(item.lines) &&
            item.lines >= 1 &&
            Number.isInteger(item.beat) &&
            item.beat >= 0,
        ) &&
        Number.isInteger(res.body.total) &&
        res.body.total >= 0 &&
        Number.isInteger(res.body.page) &&
        res.body.page >= 1 &&
        (expect.total === undefined || res.body.total === expect.total) &&
        (expect.page === undefined || res.body.page === expect.page),
      `${label}：items 字段/total/page 包络正确`,
      JSON.stringify({ total: res.body?.total, page: res.body?.page, items: items?.length }),
    )
  }
  const expectAppError = async (label, params, expectedStatus, expectedCode, options = {}) => {
    const res = await postR4Json(ctx, ctx.APPEARANCES_PATH, params, null, {
      ...options,
      method: options.method || 'POST',
      rawBody: options.rawBody !== undefined ? options.rawBody : options.body !== undefined ? JSON.stringify(options.body) : undefined,
    })
    ctx.check(
      res.status === expectedStatus &&
        res.body &&
        res.body.code === expectedCode &&
        typeof res.body.message === 'string' &&
        res.body.message.length > 0,
      `${label} → ${expectedStatus} ${expectedCode}（message 非空）`,
      JSON.stringify({ status: res.status, body: res.body }),
    )
    return res
  }

  /* ---- GET：真实样例（隆沃尔德/阿尔菲诺/贾可/雅·修特拉） ---- */
  const lw = await getApp({ speaker: '隆沃尔德', page: 1 })
  checkEnvelope(lw, 'GET speaker=隆沃尔德 page=1')
  ctx.check(
    lw.body.items.every((item) => item.questName && item.chapterTitle && item.beat >= 0),
    'GET 隆沃尔德：每任务一行且字段完整',
  )
  const lwP2 = await getApp({ speaker: '隆沃尔德', page: 2 })
  checkEnvelope(lwP2, 'GET speaker=隆沃尔德 page=2', { page: 2 })
  ctx.check(lwP2.body.items.length === 0 && lwP2.body.total === lw.body.total, 'GET 隆沃尔德：超末页 items=[] 且 total 不变')
  const lwCh69 = await getApp({ speaker: '隆沃尔德', chapter: 69, page: 1 })
  checkEnvelope(lwCh69, 'GET speaker=隆沃尔德&chapter=69')
  ctx.check(lwCh69.body.items.every((item) => item.chapterId === 69), 'GET 隆沃尔德&chapter=69：全部属于第 69 章')
  if (ctx.storyApiIsReal) {
    ctx.check(
      lw.body.total === 4 &&
        JSON.stringify(
          lw.body.items.map((item) => [
            item.questId,
            item.questName,
            item.chapterId,
            item.chapterTitle,
            item.lines,
            item.beat,
          ]),
        ) ===
          JSON.stringify([
            [65637, '如何加入双剑师行会', 69, '双剑师任务', 20, 4],
            [65638, '悄然声息的双剑师', 69, '双剑师任务', 3, 3],
            [65690, '黑市商人之死', 69, '双剑师任务', 2, 14],
            [65859, '辗转于商会间', 10006, '黑衣森林支线任务', 5, 6],
          ]),
      '真实数据：隆沃尔德出场 4 任务，按首次出场顺序含 lines/beat/章节',
      JSON.stringify(lw.body.items),
    )
    ctx.check(lwCh69.body.total === 3 && lwCh69.body.items.map((item) => item.questId).join(',') === '65637,65638,65690', '真实数据：隆沃尔德&chapter=69 → 3 项（65637/65638/65690）', JSON.stringify(lwCh69.body.items.map((item) => item.questId)))

    const al = await getApp({ speaker: '阿尔菲诺', page: 1 })
    checkEnvelope(al, 'GET speaker=阿尔菲诺 page=1')
    const alP2 = await getApp({ speaker: '阿尔菲诺', page: 2 })
    checkEnvelope(alP2, 'GET speaker=阿尔菲诺 page=2', { page: 2 })
    const alP27 = await getApp({ speaker: '阿尔菲诺', page: 27 })
    checkEnvelope(alP27, 'GET speaker=阿尔菲诺 page=27', { page: 27 })
    const alCh2 = await getApp({ speaker: '阿尔菲诺', chapter: 2, page: 1 })
    const alCh5 = await getApp({ speaker: '阿尔菲诺', chapter: 5, page: 1 })
    const alCh69 = await getApp({ speaker: '阿尔菲诺', chapter: 69, page: 1 })
    const alCh1 = await getApp({ speaker: '阿尔菲诺', chapter: 1, page: 1 })
    ctx.check(
      al.body.total === 533 &&
        JSON.stringify(al.body.items.slice(0, 4).map((item) => [item.questId, item.questName, item.chapterId, item.lines, item.beat])) ===
          JSON.stringify([
            [66047, '英雄之卵', 2, 382, 10],
            [66282, '从森林归来', 2, 7, 12],
            [66054, '远方来客', 4, 40, 3],
            [66460, '冷淡的前哨', 4, 4, 13],
          ]),
      '真实数据：阿尔菲诺 total=533，page1 前 4 项顺序/数值正确',
      JSON.stringify(al.body.items.slice(0, 4)),
    )
    ctx.check(
      alP2.body.total === 533 && al.body.items.length === 20 && alP2.body.items[0]?.questId === 66711 && alP2.body.items[0]?.lines === 20 && alP2.body.items[0]?.beat === 31,
      '真实数据：阿尔菲诺 page2 首项 66711（20 行 / beat31）',
      JSON.stringify(alP2.body.items.slice(0, 2)),
    )
    ctx.check(alP27.body.total === 533 && alP27.body.items.length === 13, '真实数据：阿尔菲诺 page27 末页 13 项', JSON.stringify({ total: alP27.body.total, items: alP27.body.items.length }))
    ctx.check(alCh2.body.total === 2 && alCh2.body.items.map((item) => item.questId).join(',') === '66047,66282', '真实数据：阿尔菲诺&chapter=2 → 66047/66282', JSON.stringify(alCh2.body.items.map((item) => item.questId)))
    ctx.check(alCh1.body.total === 0 && alCh69.body.total === 0, '真实数据：阿尔菲诺&chapter=1/69 → 0 项', JSON.stringify({ ch1: alCh1.body.total, ch69: alCh69.body.total }))
    ctx.check(alCh5.body.total === 22, '真实数据：阿尔菲诺&chapter=5 → total 22', String(alCh5.body.total))

    const jk = await getApp({ speaker: '贾可', page: 1 })
    checkEnvelope(jk, 'GET speaker=贾可 page=1')
    const jkP2 = await getApp({ speaker: '贾可', page: 2 })
    const jkCh69 = await getApp({ speaker: '贾可', chapter: 69, page: 1 })
    ctx.check(
      jk.body.total === 21 &&
        JSON.stringify(jk.body.items.slice(0, 4).map((item) => [item.questId, item.lines, item.beat])) ===
          JSON.stringify([
            [65638, 20, 6],
            [65640, 9, 2],
            [65646, 33, 4],
            [65662, 28, 2],
          ]),
      '真实数据：贾可 total=21，page1 前 4 项正确',
      JSON.stringify(jk.body.items.slice(0, 4)),
    )
    ctx.check(
      jkP2.body.total === 21 && jkP2.body.items.length === 1 && jkP2.body.items[0]?.questId === 69500 && jkP2.body.items[0]?.lines === 6 && jkP2.body.items[0]?.beat === 55 && jkP2.body.items[0]?.chapterId === 10001,
      '真实数据：贾可 page2 末页 69500（lines6/beat55/军队任务 10001）',
      JSON.stringify(jkP2.body.items),
    )
    ctx.check(jkCh69.body.total === 10, '真实数据：贾可&chapter=69 → total 10', String(jkCh69.body.total))

    const ys = await getApp({ speaker: '雅·修特拉', page: 1 })
    checkEnvelope(ys, 'GET speaker=雅·修特拉 page=1')
    ctx.check(
      ys.body.total === 311 && ys.body.items[0]?.questId === 66079 && ys.body.items[0]?.lines === 124 && ys.body.items[0]?.beat === 3 && ys.body.items[0]?.chapterId === 1,
      '真实数据：雅·修特拉 total=311，首位 66079（124 行 / beat3 / 第 1 章）',
      JSON.stringify(ys.body.items[0]),
    )
  } else {
    ctx.check(lw.body.total > 0 && lw.body.items.every((item) => item.questName && item.beat >= 0), 'mock：隆沃尔德出场返回有效任务列表')
  }

  /* ---- GET 参数错误 / 空态 / 系统过滤 ---- */
  const missingSpeaker = await getApp({ page: 1 })
  ctx.check(missingSpeaker.status === 400 && missingSpeaker.body?.code === 'missing_speaker', 'GET 缺 speaker → 400 missing_speaker', JSON.stringify(missingSpeaker.body))
  const blankSpeaker = await getApp({ speaker: '   ', page: 1 })
  ctx.check(blankSpeaker.status === 400 && blankSpeaker.body?.code === 'missing_speaker', 'GET 空白 speaker → 400 missing_speaker', JSON.stringify(blankSpeaker.body))
  const longSpeaker = await getApp({ speaker: '名'.repeat(101), page: 1 })
  ctx.check(longSpeaker.status === 400 && longSpeaker.body?.code === 'speaker_too_long', 'GET speaker 超 100 字符 → 400 speaker_too_long', JSON.stringify(longSpeaker.body))
  const badChapter = await getApp({ speaker: '隆沃尔德', chapter: 'abc' })
  ctx.check(badChapter.status === 400 && badChapter.body?.code === 'bad_chapter', 'GET chapter=abc → 400 bad_chapter', JSON.stringify(badChapter.body))
  const zeroChapter = await getApp({ speaker: '隆沃尔德', chapter: 0 })
  ctx.check(zeroChapter.status === 400 && zeroChapter.body?.code === 'bad_chapter', 'GET chapter=0 → 400 bad_chapter', JSON.stringify(zeroChapter.body))
  const unknownChapter = await getApp({ speaker: '隆沃尔德', chapter: 999999 })
  ctx.check(unknownChapter.status === 400 && unknownChapter.body?.code === 'bad_chapter', 'GET 未知 chapter → 400 bad_chapter', JSON.stringify(unknownChapter.body))
  const badPage = await getApp({ speaker: '隆沃尔德', page: 0 })
  ctx.check(badPage.status === 400 && badPage.body?.code === 'bad_page', 'GET page=0 → 400 bad_page', JSON.stringify(badPage.body))
  const hugePage = await getApp({ speaker: '隆沃尔德', page: 1000000001 })
  ctx.check(hugePage.status === 400 && hugePage.body?.code === 'bad_page', 'GET page 越界 → 400 bad_page', JSON.stringify(hugePage.body))
  const unknownSpeaker = await getApp({ speaker: '不存在的人', page: 1 })
  ctx.check(unknownSpeaker.status === 200 && unknownSpeaker.body?.total === 0 && unknownSpeaker.body.items.length === 0, 'GET 未知角色 → 200 total=0/items=[]')
  const systemSpeaker = await getApp({ speaker: '方形通用系统', page: 1 })
  ctx.check(systemSpeaker.status === 200 && systemSpeaker.body?.total === 0 && systemSpeaker.body.items.length === 0, 'GET 系统占位说话人 → 200 total=0（严格过滤）')
  const narrationSpeaker = await getApp({ speaker: '旁白', page: 1 })
  ctx.check(narrationSpeaker.status === 200 && narrationSpeaker.body?.total === 0, 'GET 旁白 → 200 total=0')
  const unknownParam = await getApp({ speaker: '隆沃尔德', foo: 'bar', page: 1 })
  checkEnvelope(unknownParam, 'GET 未知 query 参数被忽略')
  ctx.check(unknownParam.body.total === lw.body.total, 'GET 未知参数不影响结果')
  const putApp = await postR4Json(ctx, ctx.APPEARANCES_PATH, { speaker: '隆沃尔德' }, null, {
    method: 'PUT',
    rawBody: JSON.stringify({ release, questIds: [] }),
  })
  ctx.check(putApp.status === 405 && putApp.body?.code === 'method_not_allowed', '可能方法 PUT → 405 method_not_allowed', JSON.stringify(putApp.body))

  /* ---- POST 限定模式：同 URL 保留 speaker/chapter/page；真实子集数值 ---- */
  const p65637Lw = await postApp({ speaker: '隆沃尔德', page: 1 }, [R4_QUEST])
  checkEnvelope(p65637Lw, 'POST [65637] speaker=隆沃尔德')
  ctx.check(p65637Lw.body.items.every((item) => item.questId === R4_QUEST) && p65637Lw.body.items.length === 1, 'POST [65637] 隆沃尔德结果仅 65637 一项', JSON.stringify(p65637Lw.body.items))
  const p65637Al = await postApp({ speaker: '阿尔菲诺', page: 1 }, [R4_QUEST])
  const p65637Jk = await postApp({ speaker: '贾可', page: 1 }, [R4_QUEST])
  ctx.check(
    p65637Al.body?.total === 0 && p65637Jk.body?.total === 0,
    'POST [65637] 阿尔菲诺/贾可 → total 0（未回退全库）',
  )
  if (ctx.storyApiIsReal) {
    ctx.check(
      p65637Lw.body.total === 1 && p65637Lw.body.items[0]?.lines === 20 && p65637Lw.body.items[0]?.beat === 4 && p65637Lw.body.items[0]?.chapterId === 69,
      '真实数据：POST [65637] 隆沃尔德 → {65637, lines20, beat4}',
      JSON.stringify(p65637Lw.body.items),
    )
  }
  const pBothLw = await postApp({ speaker: '隆沃尔德', page: 1 }, [R4_QUEST, R4_INCOMPLETE_QUEST])
  const pBothJk = await postApp({ speaker: '贾可', page: 1 }, [R4_QUEST, R4_INCOMPLETE_QUEST])
  const pBothAl = await postApp({ speaker: '阿尔菲诺', page: 1 }, [R4_QUEST, R4_INCOMPLETE_QUEST])
  checkEnvelope(pBothLw, 'POST [65637,65638] 隆沃尔德')
  ctx.check(
    pBothLw.body.total === 2 &&
      pBothLw.body.items.map((item) => `${item.questId}:${item.lines}:${item.beat}`).join(',') === '65637:20:4,65638:3:3' &&
      pBothJk.body.total === 1 &&
      pBothJk.body.items[0]?.questId === R4_INCOMPLETE_QUEST &&
      pBothJk.body.items[0]?.lines === 20 &&
      pBothJk.body.items[0]?.beat === 6 &&
      pBothAl.body.total === 0,
    'POST [65637,65638]：隆沃尔德 2 项（65637 20/4、65638 3/3）、贾可 1 项（65638 20/6）、阿尔菲诺 0',
    JSON.stringify({ lw: pBothLw.body.items, jk: pBothJk.body.items, al: pBothAl.body.total }),
  )
  const pBothP2 = await postApp({ speaker: '隆沃尔德', page: 2 }, [R4_QUEST, R4_INCOMPLETE_QUEST])
  checkEnvelope(pBothP2, 'POST [65637,65638] 隆沃尔德 page=2', { page: 2 })
  ctx.check(pBothP2.body.total === 2 && pBothP2.body.items.length === 0, 'POST 限定超末页 page 回显且 items=[] / total 不变')
  const pOtherLw = await postApp({ speaker: '隆沃尔德', page: 1 }, [R4_QUEST, 65646])
  const pOtherJk = await postApp({ speaker: '贾可', page: 1 }, [R4_QUEST, 65646])
  ctx.check(
    pOtherLw.body.total === 1 && pOtherLw.body.items[0]?.questId === R4_QUEST && pOtherJk.body.total === 1 && pOtherJk.body.items[0]?.questId === 65646 && pOtherJk.body.items[0]?.lines === 33 && pOtherJk.body.items[0]?.beat === 4,
    'POST [65637,65646]：隆沃尔德仅 65637、贾可仅 65646（33/4）',
    JSON.stringify({ lw: pOtherLw.body.items, jk: pOtherJk.body.items }),
  )
  const pEmpty = await postApp({ speaker: '隆沃尔德', page: 3, chapter: 69 }, [])
  checkEnvelope(pEmpty, 'POST questIds=[] speaker=隆沃尔德 page=3&chapter=69', { total: 0, page: 3 })
  ctx.check(pEmpty.body.items.length === 0, 'POST questIds=[] → 200 total=0/page 回显/items=[]（不回退全库）')
  const pChapter = await postApp({ speaker: '隆沃尔德', chapter: 69, page: 1 }, [R4_INCOMPLETE_QUEST])
  const pChapterJk = await postApp({ speaker: '贾可', chapter: 69, page: 1 }, [R4_INCOMPLETE_QUEST])
  checkEnvelope(pChapter, 'POST [65638] speaker=隆沃尔德&chapter=69')
  ctx.check(
    pChapter.body.total === 1 && pChapter.body.items[0]?.questId === R4_INCOMPLETE_QUEST && pChapterJk.body.total === 1 && pChapterJk.body.items[0]?.questId === R4_INCOMPLETE_QUEST,
    'POST chapter=69&[65638]：隆沃尔德 1 项、贾可 1 项',
  )
  const pDupOrder = await postApp({ speaker: '隆沃尔德', page: 1 }, [R4_INCOMPLETE_QUEST, R4_QUEST, R4_QUEST])
  ctx.check(pDupOrder.status === 200 && pDupOrder.body.total === pBothLw.body.total && pDupOrder.body.items.map((item) => item.questId).join(',') === '65637,65638', 'POST 重复/乱序 questIds 去重且顺序按首次出场一致')

  /* ---- POST 全量 5,215 IDs 与 GET 等价（分页/顺序） ---- */
  const allIds = catalogOrder.slice()
  const postAllLw = await postApp({ speaker: '隆沃尔德', page: 1 }, allIds)
  checkEnvelope(postAllLw, 'POST 全量 IDs speaker=隆沃尔德 page=1')
  ctx.check(
    postAllLw.status === 200 &&
      postAllLw.body.total === lw.body.total &&
      JSON.stringify(postAllLw.body.items) === JSON.stringify(lw.body.items),
    'POST 全量 questIds 与 GET 逐项一致（隆沃尔德 page1）',
    JSON.stringify({ get: lw.body.total, post: postAllLw.body.total, ids: allIds.length }),
  )
  const getJkP2 = await getApp({ speaker: '贾可', page: 2 })
  const postAllJkP2 = await postApp({ speaker: '贾可', page: 2 }, allIds)
  ctx.check(
    postAllJkP2.status === 200 &&
      postAllJkP2.body.total === getJkP2.body.total &&
      JSON.stringify(postAllJkP2.body.items) === JSON.stringify(getJkP2.body.items),
    'POST 全量 questIds 与 GET 逐项一致（贾可 page2）',
    JSON.stringify({ get: getJkP2.body.total, post: postAllJkP2.body.total }),
  )

  /* ---- POST 错误矩阵（校验顺序/错误码/畸形体/不污染 GET） ---- */
  const rawPost = (params, options) => postR4Json(ctx, ctx.APPEARANCES_PATH, params, null, options)
  await expectAppError('appearances stale release（空数组）', { speaker: '隆沃尔德', page: 1 }, 409, 'stale_release', { body: { release: 'old-release-e2e', questIds: [] } })
  await expectAppError('appearances stale release（含 ID）', { speaker: '隆沃尔德', page: 1 }, 409, 'stale_release', { body: { release: 'old-release-e2e', questIds: [R4_QUEST] } })
  await expectAppError('appearances 未知 ID 999999', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_quest_ids', { body: { release, questIds: [999999] } })
  await expectAppError('appearances 未知 ID 1', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_quest_ids', { body: { release, questIds: [1] } })
  await expectAppError('appearances bool ID', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_quest_ids', { body: { release, questIds: [true] } })
  await expectAppError('appearances float ID', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_quest_ids', { body: { release, questIds: [65637.5] } })
  await expectAppError('appearances string ID', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_quest_ids', { body: { release, questIds: ['65637'] } })
  await expectAppError('appearances zero ID', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_quest_ids', { body: { release, questIds: [0] } })
  await expectAppError('appearances negative ID', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_quest_ids', { body: { release, questIds: [-1] } })
  await expectAppError('appearances unsafe int ID', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_quest_ids', { body: { release, questIds: [9007199254740992] } })
  await expectAppError('appearances questIds 非数组', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_quest_ids', { body: { release, questIds: {} } })
  await expectAppError('appearances 缺 questIds', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_quest_ids', { body: { release } })
  await expectAppError('appearances release 缺失', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_release', { body: { questIds: [] } })
  await expectAppError('appearances release 非字符串', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_release', { body: { release: 123, questIds: [] } })
  await expectAppError('appearances release 空串', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_release', { body: { release: '', questIds: [] } })
  await expectAppError('appearances release 非法字符', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_release', { body: { release: 'bad release!', questIds: [] } })
  await expectAppError('appearances release 超长', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_release', { body: { release: 'a'.repeat(129), questIds: [] } })
  await expectAppError('appearances 无 Content-Type', { speaker: '隆沃尔德', page: 1 }, 415, 'unsupported_media_type', { body: { release, questIds: [] }, contentType: null })
  await expectAppError('appearances text/plain', { speaker: '隆沃尔德', page: 1 }, 415, 'unsupported_media_type', { body: { release, questIds: [] }, contentType: 'text/plain' })
  await expectAppError('appearances 空 body', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_body', { rawBody: '' })
  await expectAppError('appearances 非法 JSON', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_body', { rawBody: '{' })
  await expectAppError('appearances JSON 数组', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_body', { rawBody: '[]' })
  await expectAppError('appearances JSON null', { speaker: '隆沃尔德', page: 1 }, 400, 'bad_body', { rawBody: 'null' })
  const hugeBody = `{"release":"${release}","questIds":[${Array(180000).fill(String(R4_QUEST)).join(',')}]}`
  await expectAppError('appearances body 超 1MiB', { speaker: '隆沃尔德', page: 1 }, 413, 'payload_too_large', { rawBody: hugeBody })
  if (ctx.storyApiIsReal) {
    await expectAppError('appearances 校验顺序：缺 speaker 优先于坏 body', {}, 400, 'missing_speaker', { rawBody: '{' })
    await expectAppError('appearances 校验顺序：bad chapter 优先于坏 body', { speaker: '隆沃尔德', chapter: 'abc' }, 400, 'bad_chapter', { rawBody: '{' })
    await expectAppError('appearances 校验顺序：缺 speaker 优先于 stale release', {}, 400, 'missing_speaker', { body: { release: 'old-release-e2e', questIds: [] } })
  }
  const dup = await postApp({ speaker: '隆沃尔德', page: 1 }, [R4_QUEST, R4_QUEST, R4_QUEST])
  ctx.check(dup.status === 200 && dup.body.total === 1 && dup.body.items[0]?.questId === R4_QUEST, 'POST 合法重复 ID 允许并去重')

  /* ---- 错误后 GET 不受污染 ---- */
  const getAfterSearch = await ctx.fetchStoryJson(ctx.paths.SEARCH_PATH, { q: '水晶', page: 1 })
  const getAfterChars = await ctx.fetchStoryJson(ctx.paths.CHARACTERS_PATH, { page: 1 })
  const getAfterApp = await getApp({ speaker: '隆沃尔德', page: 1 })
  ctx.check(
    getAfterSearch.status === 200 && (ctx.storyApiIsReal ? getAfterSearch.body.total === 3307 : getAfterSearch.body.total > 0),
    '错误/POST 后 GET /api/story/search 保持普通模式不变',
    JSON.stringify({ status: getAfterSearch.status, total: getAfterSearch.body?.total }),
  )
  ctx.check(
    getAfterChars.status === 200 && (ctx.storyApiIsReal ? getAfterChars.body.total === 3887 : getAfterChars.body.total > 0),
    '错误/POST 后 GET /api/story/characters 保持不变',
    JSON.stringify({ status: getAfterChars.status, total: getAfterChars.body?.total }),
  )
  ctx.check(
    getAfterApp.status === 200 && getAfterApp.body.total === lw.body.total,
    '错误/POST 后 GET /api/story/appearances 保持不变（不回退/不污染）',
  )
}

/* ========================================================================== */
/* 四轮前置数据包契约（story/prerequisites/<release>.json）                    */
/* ========================================================================== */

async function runRound4PrereqsData(ctx, fixture) {
  console.log('\n  ── 四轮前置包：schema/全量统计/真实样例/同名 OR 分支/unknown 语义 ──')
  const { release, catalogOrder, questById } = fixture
  ctx.check(
    fixture.prereqStatus === 200 && !!fixture.prereqBody,
    '前置包可访问：GET /story/prerequisites/<release>.json → 200 JSON',
    JSON.stringify({ status: fixture.prereqStatus, body: fixture.prereqBody ? 'json' : String(fixture.prereqBody) }),
  )
  if (fixture.prereqStatus !== 200 || !fixture.prereqBody) return
  const body = fixture.prereqBody
  ctx.check(
    JSON.stringify(Object.keys(body).sort()) === JSON.stringify(['quests', 'release']) && body.release === release,
    '前置包顶层仅 {release,quests} 且 release 与 manifest 一致',
    JSON.stringify({ keys: Object.keys(body), release: body.release }),
  )
  const quests = body.quests
  const questIds = new Set(catalogOrder)
  ctx.check(quests && typeof quests === 'object' && !Array.isArray(quests), '前置包 quests 为对象')
  const keys = Object.keys(quests || {})
  ctx.check(keys.length === catalogOrder.length && keys.length === questById.size, '前置包包含全部目录任务（5,215 项）', `${keys.length} / ${catalogOrder.length}`)
  let schemaOk = true
  let mutualOk = true
  let idsOk = true
  let sortedOk = true
  let keysOk = true
  const counts = {
    knownAll: 0,
    knownAny: 0,
    knownNone: 0,
    unknown: 0,
    unknownAll: 0,
    unknownAny: 0,
    unknownNone: 0,
  }
  for (const [key, entry] of Object.entries(quests || {})) {
    if (!/^[1-9]\d*$/.test(key) || !Number.isSafeInteger(Number(key)) || !questIds.has(Number(key))) {
      keysOk = false
      continue
    }
    const entryKeys = entry && typeof entry === 'object' && !Array.isArray(entry) ? Object.keys(entry).sort() : []
    if (JSON.stringify(entryKeys) !== JSON.stringify(['all', 'any', 'unknown'])) schemaOk = false
    if (!Array.isArray(entry?.all) || !Array.isArray(entry?.any) || typeof entry?.unknown !== 'boolean') {
      schemaOk = false
      continue
    }
    if (entry.all.length > 0 && entry.any.length > 0) mutualOk = false
    for (const field of ['all', 'any']) {
      const arr = entry[field]
      let prev = 0
      for (const id of arr) {
        if (!Number.isSafeInteger(id) || id <= 0 || !questIds.has(id)) idsOk = false
        if (id <= prev) sortedOk = false
        prev = id
      }
    }
    if (entry.unknown) counts.unknown += 1
    if (entry.all.length > 0) {
      if (entry.unknown) counts.unknownAll += 1
      else counts.knownAll += 1
    } else if (entry.any.length > 0) {
      if (entry.unknown) counts.unknownAny += 1
      else counts.knownAny += 1
    } else if (entry.unknown) counts.unknownNone += 1
    else counts.knownNone += 1
  }
  ctx.check(schemaOk, '前置包每个 entry 结构精确为 {all:[],any:[],unknown:boolean}')
  ctx.check(keysOk, '前置包 key 均为当前目录正整数任务 ID 字符串')
  ctx.check(mutualOk, '前置包 all/any 互斥且最多一项非空')
  ctx.check(idsOk, '前置包 all/any 内 ID 均为当前 release 目录内正整数')
  ctx.check(sortedOk, '前置包 all/any 数组升序去重')
  ctx.check(
    counts.knownAll === 4046 &&
      counts.knownAny === 93 &&
      counts.knownNone === 853 &&
      counts.unknown === 223 &&
      counts.unknownAll === 187 &&
      counts.unknownAny === 7 &&
      counts.unknownNone === 29,
    '真实前置包统计：已知 all 4,046 / any 93 / none 853 / unknown 223（其中 unknown all 187 / any 7 / none 29）',
    JSON.stringify(counts),
  )

  const expectEntry = (qid, expected, label) => {
    const actual = quests[String(qid)]
    ctx.check(actual && JSON.stringify(actual) === JSON.stringify(expected), label, JSON.stringify(actual))
  }
  expectEntry(65637, { all: [], any: [], unknown: false }, '样例 65637：无前置')
  expectEntry(65638, { all: [65637], any: [], unknown: false }, '样例 65638：all [65637]')
  expectEntry(65646, { all: [65640], any: [], unknown: false }, '样例 65646：all [65640]')
  expectEntry(65635, { all: [65633, 65634], any: [], unknown: false }, '样例 65635：AND 多前置 [65633,65634]')
  expectEntry(65571, { all: [65559, 65583], any: [], unknown: false }, '样例 65571：all [65559,65583]')
  expectEntry(66083, { all: [66051, 66059, 66063], any: [], unknown: false }, '样例 66083：all [66051,66059,66063]')
  expectEntry(65564, { all: [], any: [65621, 65659, 65660], unknown: false }, '样例 65564：OR 分支 [65621,65659,65660]')
  expectEntry(66049, { all: [], any: [66219, 66220, 66221], unknown: false }, '样例 66049：OR 分支 [66219,66220,66221]')
  expectEntry(67004, { all: [], any: [67001, 67002, 67003], unknown: false }, '样例 67004：OR 分支 [67001,67002,67003]')
  expectEntry(68779, { all: [68837], any: [], unknown: true }, '样例 68779：all [68837] 且 unknown=true')
  expectEntry(66557, { all: [], any: [67089], unknown: true }, '样例 66557：any [67089] 且 unknown=true')
  expectEntry(66216, { all: [66047], any: [], unknown: true }, '样例 66216：all [66047] 且 unknown=true')
  expectEntry(67001, { all: [], any: [], unknown: true }, '样例 67001：空且 unknown=true')

  /* 同名 OR 分支：不同 qid 但目录显示名相同，必须按 ID 处理 */
  const branchNames = R4_SAME_NAME_BRANCH_IDS.map((id) => questById.get(id)?.name)
  ctx.check(
    branchNames.every((name) => typeof name === 'string' && name.length > 0) &&
      branchNames.every((name) => name === branchNames[0]),
    '同名分支：65564 的 OR 三支 65621/65659/65660 显示名相同（冒险者入门）',
    JSON.stringify(R4_SAME_NAME_BRANCH_IDS.map((id) => [id, questById.get(id)?.name])),
  )
  ctx.check(new Set(R4_SAME_NAME_BRANCH_IDS).size === 3, '同名分支：三个分支为不同 qid（不可按名字合并）')

  /* 保守闭包期望值：按纯 ID 推导；unknown 不采用已知 all/any；OR 取分支闭包交集 */
  const map = new Map(Object.entries(quests))
  const closure = (selected, completed = []) =>
    computeConservativePrereqs(map, selected, { completed, catalogOrder })
  const c65638 = closure([65638])
  ctx.check(JSON.stringify(c65638.ids) === JSON.stringify([65637]) && !c65638.unknown, '闭包 65638 → [65637]（默认未勾选建议）', JSON.stringify(c65638))
  const c65646 = closure([65646])
  ctx.check(JSON.stringify(c65646.ids) === JSON.stringify([65637, 65638, 65640]) && !c65646.unknown, '闭包 65646（连续 all 链）→ [65637,65638,65640]', JSON.stringify(c65646))
  const c65635 = closure([65635])
  ctx.check(
    JSON.stringify(c65635.ids) === JSON.stringify([65735, 65639, 65631, 65633, 65634]) && !c65635.unknown,
    '闭包 65635（AND 并集 + 递归）→ [65735,65639,65631,65633,65634]',
    JSON.stringify(c65635),
  )
  const c65564 = closure([R4_SAME_NAME_BRANCH_QUEST])
  ctx.check(
    JSON.stringify(c65564.ids) === JSON.stringify([65575]) && !c65564.unknown,
    '闭包 65564（同名 OR 三支交集）→ 仅共同前置 [65575]，不包含任何分支 65621/65659/65660',
    JSON.stringify(c65564),
  )
  ctx.check(
    !c65564.ids.includes(65621) && !c65564.ids.includes(65659) && !c65564.ids.includes(65660),
    '保守闭包不把同名 OR 分支任务本身当共同前置',
  )
  const c66049 = closure([66049])
  ctx.check(
    JSON.stringify(c66049.ids) === JSON.stringify([]) && c66049.unknown === true,
    '闭包 66049（OR 三分支无共同已知前置，且分支前置含 unknown）→ 空建议 + unknown 提示',
    JSON.stringify(c66049),
  )
  for (const qid of [68779, 66557, 66216, 67001]) {
    const result = closure([qid])
    ctx.check(
      result.ids.length === 0 && result.unknown === true,
      `闭包 ${qid}（unknown=true）→ 停止且不采用已知 all/any（无建议 + unknown 提示）`,
      JSON.stringify(result),
    )
  }
  ctx.check(
    !closure([68779]).ids.includes(68837) && !closure([66557]).ids.includes(67089) && !closure([66216]).ids.includes(66047),
    'unknown 任务的已知 all/any 部分不得作为建议（68779/66557/66216）',
  )
  const cMulti = closure([65638, 65646])
  ctx.check(JSON.stringify(cMulti.ids) === JSON.stringify([65637, 65640]), '多选 [65638,65646] 并集并扣除已选 → [65637,65640]', JSON.stringify(cMulti))
  const cCompleted = closure([65638, 65646], [65637, 65638])
  ctx.check(JSON.stringify(cCompleted.ids) === JSON.stringify([65640]), '已完成项从建议中扣除：selected [65638,65646] completed [65637,65638] → [65640]', JSON.stringify(cCompleted))
  const c65571 = closure([65571])
  ctx.check(
    JSON.stringify(c65571.ids) === JSON.stringify([65559, 65583]) &&
      !c65571.ids.includes(65754) &&
      !c65571.ids.includes(65668),
    '闭包 65571（all [65559,65583]；65583 的 OR 分支 65559 与 65754 交集为空）→ 仅 [65559,65583]，不猜测 65754/65668',
    JSON.stringify(c65571),
  )
}

/* ========================================================================== */
/* 四轮 UI 阶段（待功能落盘后补全；先占位）                                     */
/* ========================================================================== */

async function runRound4AppearancesUi(ctx, fixture) {
  console.log('\n  ── 四轮角色出场：列表/分页/章节/精确跳读/保留角色筛选/响应 release 不一致不误标 ──')
  const { release, version } = fixture

  /* ---- A1：隆沃尔德出场列表 + 原点选角色筛选保留 + 精确跳读 65638 beat3 → 第 4 行 ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenCharacterBrowser(ctx, page, { searchName: '隆沃尔德' })
      let dialog = page.locator('.char-dialog')
      ctx.check(
        (await dialog.getAttribute('data-view')) === 'characters' &&
          ctx.normalizeWhitespace(await page.locator('.char-row[data-char-name="隆沃尔德"] .char-name').innerText()) === '隆沃尔德',
        'A1：角色列表按名搜索命中隆沃尔德，默认视图 data-view=characters',
      )
      const appearBtn = page.locator('.char-row[data-char-name="隆沃尔德"] [data-testid="character-appearances"]')
      await appearBtn.waitFor({ state: 'visible', timeout: 8000 })
      ctx.check(
        (await appearBtn.getAttribute('aria-label')) === '按任务浏览「隆沃尔德」的出场' &&
          ctx.normalizeWhitespace(await appearBtn.innerText()).includes('按任务'),
        'A1：角色行提供「按任务」出场入口及完整 aria-label',
      )

      /* 原「点选角色 → 精确筛选」路径保持 */
      const selectRespPromise = page.waitForResponse(
        (r) => r.request().method() === 'GET' && ctx.isSearchResponse(r),
        { timeout: 25000 },
      )
      await page.locator('.char-row[data-char-name="隆沃尔德"] .char-row-main').click()
      const selectResp = await selectRespPromise
      const selectBody = await selectResp.json().catch(() => null)
      await ctx.waitDialogClosed(page)
      await page.waitForFunction(
        (count) => document.querySelectorAll('.ex-hit').length === count,
        selectBody?.items?.length ?? 1,
        { timeout: 15000 },
      )
      ctx.check(
        ctx.parseHashQuery(page).get('speaker') === '隆沃尔德' && (await page.locator('.ex-hit').count()) > 0,
        'A1：点选角色行仍按说话人筛选检索并关闭弹层（原路径保留）',
        ctx.currentHash(page),
      )
      await page.locator('.ex-clear-form').click()
      await page.waitForFunction(() => !document.querySelector('.ex-results'), null, { timeout: 10000 }).catch(() => {})
      await r4Sleep(150)

      /* 打开出场视图 */
      await r4OpenCharacterBrowser(ctx, page, { searchName: '隆沃尔德' })
      await r4OpenAppearances(ctx, page, '隆沃尔德')
      await r4WaitAppearancesSettled(page)
      dialog = page.locator('.char-dialog')
      const panel = page.locator('.appearance-panel[data-testid="appearance-panel"]')
      const appearanceGets = r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET')
      ctx.check(
        appearanceGets.length === 1 &&
          r4RequestQuery(appearanceGets[0]).get('speaker') === '隆沃尔德' &&
          r4RequestQuery(appearanceGets[0]).get('page') === '1' &&
          !r4RequestQuery(appearanceGets[0]).has('chapter'),
        'A1：出场列表普通模式 GET /api/story/appearances?speaker=隆沃尔德&page=1',
        JSON.stringify(appearanceGets.map((entry) => entry.url)),
      )
      ctx.check(
        (await dialog.getAttribute('data-view')) === 'appearances' &&
          (await dialog.getAttribute('data-completed-only')) === 'false' &&
          (await dialog.getAttribute('data-progress-scope-ready')) === 'true',
        'A1：进入出场视图 data-view=appearances（弹层保留、普通模式就绪）',
      )
      ctx.check(
        (await panel.getAttribute('data-speaker')) === '隆沃尔德' &&
          (await panel.getAttribute('data-page')) === '1' &&
          (await panel.getAttribute('data-total')) === '4' &&
          (await panel.getAttribute('data-release')) === release &&
          (await panel.getAttribute('data-version')) === version &&
          (await panel.getAttribute('data-manifest-release')) === release &&
          (await panel.getAttribute('data-progress-release')) === release,
        'A1：出场面板 data-speaker/page/total/release/version 与 manifest 一致',
        JSON.stringify({
          speaker: await panel.getAttribute('data-speaker'),
          total: await panel.getAttribute('data-total'),
          release: await panel.getAttribute('data-release'),
          manifest: await panel.getAttribute('data-manifest-release'),
        }),
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('.appearance-title').innerText()).includes('按任务浏览') &&
          ctx.normalizeWhitespace(await page.locator('.appearance-character').innerText()) === '隆沃尔德',
        'A1：出场标题为「按任务浏览 隆沃尔德」',
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('.appearance-scope').innerText()) === '统计范围：全部章节' &&
          ctx.normalizeWhitespace(await page.locator('.appearance-order-note').innerText()) === '按目录首次出场顺序排列',
        'A1：出场范围=全部章节，标明按目录首次出场顺序排列',
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="appearance-total"]').innerText()) === '共 4 个出场任务' &&
          (await page.locator('.appearance-pagination').count()) === 0,
        'A1：出场总数=共 4 个出场任务；未超 20 条不渲染分页',
        await page.locator('[data-testid="appearance-total"]').innerText(),
      )
      const rows = await r4ReadAppearanceRows(page)
      ctx.check(
        JSON.stringify(rows.map((row) => [row.order, row.questId, row.beat, row.lines])) ===
          JSON.stringify([
            [1, 65637, 4, '台词 20'],
            [2, 65638, 3, '台词 3'],
            [3, 65690, 14, '台词 2'],
            [4, 65859, 6, '台词 5'],
          ].map((item) => [item[0], item[1], item[2], item[3]])),
        'A1：隆沃尔德出场 4 项按目录顺序（65637/65638/65690/65859），order/beat/lines 正确',
        JSON.stringify(rows.map((row) => [row.order, row.questId, row.beat, row.lines])),
      )
      ctx.check(
        rows[0].orderText === '目录第 1 场' &&
          rows[0].questName === '如何加入双剑师行会' &&
          rows[0].questIdText === '#65637' &&
          rows[0].chapter === '第 69 章 · 双剑师任务' &&
          rows[0].beatText === '首句：第 5 行' &&
          rows[0].aria === '按目录第 1 场跳读「如何加入双剑师行会」，从第 5 行开始' &&
          rows[0].text.includes('从首句跳读'),
        'A1：出场行文案/aria 完整（目录第 N 场、任务名 #id、章节、台词、首句 1-based、从首句跳读）',
        JSON.stringify(rows[0]),
      )
      ctx.check(
        rows[3].chapter === '分类篇 · 黑衣森林支线任务' && rows[3].beatText === '首句：第 7 行',
        'A1：分类篇章节与 1-based 首句行号显示正确（65859 分类篇 · 黑衣森林支线任务 / 第 7 行）',
        JSON.stringify(rows[3]),
      )
      ctx.check(
        ctx.parseHashQuery(page).get('speaker') === null && (await dialog.isVisible()),
        'A1：打开出场列表不改变 Explore speaker 筛选、不关闭弹层',
        ctx.currentHash(page),
      )
      const searchReqBeforeJump = r4Requests(ctx, info, ctx.SEARCH_PATH).length
      await ctx.shot(page, 'r4-appearances-longwoerde')

      /* 精确跳读 65638 beat3（零基）→ 第 4 行 */
      await page
        .locator('.appearance-row-item[data-quest-id="65638"] [data-testid="appearance-item"]')
        .click()
      await ctx.waitForReader(page, { questName: '悄然声息的双剑师' })
      await ctx.waitDialogClosed(page)
      await page.waitForFunction(
        (expected) => window.location.hash === expected,
        `#story/65638/3/${release}`,
        { timeout: 12000 },
      )
      await ctx.waitForLocator(page, ['已定位到指定行', '第 4 行'])
      ctx.check(
        (await page.locator('.sr-article .is-located, .sr-beat.is-located').count()) > 0 &&
          (await page.locator('.sr-locator.is-release-mismatch').count()) === 0,
        'A1：点击出场任务精确跳读 65638 beat3 → 阅读器定位第 4 行（同版本无版本不一致）',
        ctx.currentHash(page),
      )
      ctx.check(
        r4Requests(ctx, info, ctx.SEARCH_PATH).length === searchReqBeforeJump &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'POST').length === 0 &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET').length === 1,
        'A1：出场跳读不触发说话人检索/额外出场请求（仅 1 次 GET）',
      )
      ctx.assertClean(info, 'task61 角色出场列表与精确跳读')
    } finally {
      await context.close()
    }
  }

  /* ---- A2：贾可分页（21 项 / 2 页）+ 返回焦点 + 章节范围 69 隆沃尔德 3 项 ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenCharacterBrowser(ctx, page, { searchName: '贾可' })
      await r4OpenAppearances(ctx, page, '贾可')
      await r4WaitAppearancesSettled(page)
      let panel = page.locator('.appearance-panel')
      let rows = await r4ReadAppearanceRows(page)
      ctx.check(
        (await panel.getAttribute('data-total')) === '21' &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="appearance-total"]').innerText()) === '共 21 个出场任务',
        'A2：贾可出场总数=共 21 个出场任务',
        JSON.stringify({ total: await panel.getAttribute('data-total') }),
      )
      ctx.check(
        rows.length === 20 &&
          rows[0].order === 1 &&
          rows[0].questId === 65638 &&
          rows[0].beat === 6 &&
          rows[0].lines === '台词 20' &&
          rows[0].orderText === '目录第 1 场',
        'A2：贾可 page1 共 20 行，首行 65638（beat6 / 台词 20 / 目录第 1 场）',
        JSON.stringify(rows[0]),
      )
      ctx.check(
        rows[19].order === 20 && (await page.locator('.appearance-page-info').innerText()).trim() === '第 1 / 2 页' &&
          (await page.locator('[data-testid="appearance-prev"]').isDisabled()) &&
          (await page.locator('[data-testid="appearance-next"]').isEnabled()),
        'A2：第 1 / 2 页，上一页禁用、下一页可用',
      )
      const page2RespPromise = page.waitForResponse(
        (r) =>
          isR4AppearancesResponse(r) &&
          r.request().method() === 'GET' &&
          new URL(r.url()).searchParams.get('page') === '2',
        { timeout: 20000 },
      )
      await page.locator('[data-testid="appearance-next"]').click()
      await page2RespPromise
      await r4WaitAppearancesSettled(page)
      rows = await r4ReadAppearanceRows(page)
      ctx.check(
        rows.length === 1 &&
          rows[0].order === 21 &&
          rows[0].questId === 69500 &&
          rows[0].beat === 55 &&
          rows[0].lines === '台词 6' &&
          rows[0].chapter === '分类篇 · 军队任务' &&
          rows[0].beatText === '首句：第 56 行' &&
          rows[0].orderText === '目录第 21 场',
        'A2：贾可 page2 仅 69500（order21 / beat55 / 台词 6 / 分类篇 · 军队任务）',
        JSON.stringify(rows[0]),
      )
      ctx.check(
        (await page.locator('.appearance-page-info').innerText()).trim() === '第 2 / 2 页' &&
          (await page.locator('[data-testid="appearance-prev"]').isEnabled()) &&
          (await page.locator('[data-testid="appearance-next"]').isDisabled()),
        'A2：第 2 / 2 页，下一页禁用、上一页可用',
      )
      const jkGets = r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET')
      ctx.check(
        jkGets.length === 2 &&
          r4RequestQuery(jkGets[1]).get('speaker') === '贾可' &&
          r4RequestQuery(jkGets[1]).get('page') === '2' &&
          !r4RequestQuery(jkGets[1]).has('chapter') &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'POST').length === 0,
        'A2：翻页 GET 保留 speaker、仅 page=2 变化，无 POST',
      )
      await ctx.shot(page, 'r4-appearances-jia-ke-page2')
      await page.locator('[data-testid="appearance-back"]').click()
      await page.waitForFunction(() => !document.querySelector('.appearance-panel'), null, { timeout: 8000 })
      await r4Sleep(140)
      const activeBack = await page.evaluate(() => {
        const el = document.activeElement
        return {
          cls: String(el?.className || ''),
          row: el?.closest?.('.char-row')?.getAttribute('data-char-name') || '',
          testid: el?.getAttribute?.('data-testid') || '',
        }
      })
      ctx.check(
        (await page.locator('.char-dialog').getAttribute('data-view')) === 'characters' &&
          activeBack.cls.includes('char-appear-btn') &&
          activeBack.row === '贾可',
        'A2：返回角色列表后 data-view=characters 且焦点回原「按任务」按钮',
        JSON.stringify(activeBack),
      )
      await page.keyboard.press('Escape')
      await ctx.waitDialogClosed(page)

      /* 章节范围 69：只显示第 69 章 3 项 */
      await page.locator('select[name="chapter"]').selectOption('69')
      await r4Sleep(180)
      await r4OpenCharacterBrowser(ctx, page, { searchName: '隆沃尔德' })
      await r4OpenAppearances(ctx, page, '隆沃尔德')
      await r4WaitAppearancesSettled(page)
      panel = page.locator('.appearance-panel')
      rows = await r4ReadAppearanceRows(page)
      const lwChGets = r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET')
      const chReq = lwChGets[lwChGets.length - 1]
      ctx.check(
        r4RequestQuery(chReq).get('speaker') === '隆沃尔德' &&
          r4RequestQuery(chReq).get('chapter') === '69' &&
          r4RequestQuery(chReq).get('page') === '1',
        'A2：章节范围 69 时出场请求保留 speaker/chapter=69/page=1',
        JSON.stringify(chReq?.url),
      )
      ctx.check(
        (await panel.getAttribute('data-total')) === '3' &&
          ctx.normalizeWhitespace(await page.locator('.appearance-scope').innerText()) === '统计范围：第 69 章 · 双剑师任务' &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="appearance-total"]').innerText()) === '共 3 个出场任务' &&
          JSON.stringify(rows.map((row) => row.questId)) === JSON.stringify([65637, 65638, 65690]),
        'A2：章节 69 出场仅 65637/65638/65690 三项，范围标注章节名',
        JSON.stringify({ rows: rows.map((row) => row.questId), scope: await page.locator('.appearance-scope').innerText() }),
      )
      await ctx.shot(page, 'r4-appearances-chapter69')
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('.appearance-panel'), null, { timeout: 8000 })
      await page.keyboard.press('Escape')
      await ctx.waitDialogClosed(page)
      ctx.assertClean(info, 'task61 角色出场分页与章节')
    } finally {
      await context.close()
    }
  }

  /* ---- A3：普通模式响应 release 为旧版 → 保留旧 release 跳读，不补当前版本、不误标行号 ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    const oldRelease = 'old-release-e2e'
    const oldVersion = 'old-version-e2e'
    const oldEnvelope = {
      release: oldRelease,
      version: oldVersion,
      total: 1,
      page: 1,
      items: [
        {
          questId: R4_INCOMPLETE_QUEST,
          questName: '悄然声息的双剑师',
          chapterId: 69,
          chapterTitle: '双剑师任务',
          lines: 3,
          beat: 3,
        },
      ],
    }
    let appearanceRequests = 0
    await context.route(`**${ctx.APPEARANCES_PATH}*`, async (route) => {
      appearanceRequests += 1
      await r4FulfillJson(route, oldEnvelope)
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenCharacterBrowser(ctx, page, { searchName: '隆沃尔德' })
      const catalogBefore = r4Requests(ctx, info, `/story/${release}/catalog.json`).length
      const manifestBefore = r4Requests(ctx, info, '/story/manifest.json').length
      await r4OpenAppearances(ctx, page, '隆沃尔德')
      await r4WaitAppearancesSettled(page)
      const panel = page.locator('.appearance-panel')
      const rows = await r4ReadAppearanceRows(page)
      ctx.check(
        appearanceRequests === 1 &&
          (await panel.getAttribute('data-release')) === oldRelease &&
          (await panel.getAttribute('data-version')) === oldVersion &&
          (await panel.getAttribute('data-manifest-release')) === release &&
          (await panel.getAttribute('data-total')) === '1',
        'A3：出场响应旧 release 仍显示行，面板 data-release/data-version 保留响应原值并区别于 manifest',
        JSON.stringify({
          requests: appearanceRequests,
          release: await panel.getAttribute('data-release'),
          version: await panel.getAttribute('data-version'),
          manifest: await panel.getAttribute('data-manifest-release'),
        }),
      )
      ctx.check(
        rows.length === 1 &&
          rows[0].questId === R4_INCOMPLETE_QUEST &&
          rows[0].beat === 3 &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="appearance-total"]').innerText()) === '共 1 个出场任务',
        'A3：旧 release 响应行正常展示（65638 / beat3 / 1 个出场任务）',
      )
      await ctx.shot(page, 'r4-appearances-old-release')
      await page
        .locator('.appearance-row-item[data-quest-id="65638"] [data-testid="appearance-item"]')
        .click()
      await ctx.waitForReader(page, { questName: '悄然声息的双剑师' })
      await ctx.waitDialogClosed(page)
      await page.waitForFunction(
        (expected) => window.location.hash === expected,
        `#story/65638/3/${oldRelease}`,
        { timeout: 12000 },
      )
      await page.waitForFunction(
        () => !!document.querySelector('.sr-locator.is-release-mismatch'),
        null,
        { timeout: 12000 },
      )
      const locatorTitle = ctx.normalizeWhitespace(await page.locator('.sr-locator-title').innerText())
      const locatorNote = ctx.normalizeWhitespace(await page.locator('.sr-locator-note').innerText())
      ctx.check(
        ctx.currentHash(page) === `#story/65638/3/${oldRelease}` &&
          locatorTitle === '无法准确定位指定行' &&
          locatorNote.includes(oldRelease) &&
          locatorNote.includes(release),
        'A3：跳读保留来源版本 old-release-e2e（hash/链接版本未被当前 manifest 替换），阅读器提示版本不一致',
        JSON.stringify({ hash: ctx.currentHash(page), locatorTitle, locatorNote }),
      )
      ctx.check(
        (await page.locator('.sr-article .is-located, .sr-beat.is-located').count()) === 0 &&
          (await page.locator('.sr-locator.is-release-mismatch').count()) === 1,
        'A3：旧版本行号不被当作当前版本定位/高亮（无 .is-located，不误标）',
      )
      const oldStaticReqs = info.requestLog.filter((entry) =>
        r4RequestPath(entry.url).startsWith(`/story/${oldRelease}/`),
      )
      const catalogAfter = r4Requests(ctx, info, `/story/${release}/catalog.json`).length
      const manifestAfter = r4Requests(ctx, info, '/story/manifest.json').length
      ctx.check(
        oldStaticReqs.length === 0 &&
          catalogAfter <= catalogBefore + 1 &&
          manifestAfter <= manifestBefore + 1,
        'A3：跳读旧版本仅打开当前任务（Reader 读取当前 manifest/catalog 各至多 1 次）；不请求 old-release 静态资源、不重复重载目录',
        JSON.stringify({
          oldStaticReqs: oldStaticReqs.map((entry) => entry.url),
          catalog: [catalogBefore, catalogAfter],
          manifest: [manifestBefore, manifestAfter],
        }),
      )
      ctx.assertClean(info, 'task61 出场响应旧 release 不误标')
    } finally {
      await context.close()
    }
  }

  /* ---- A4：普通模式响应 release 缺失/非法 → 整包错误态、无行、无自动重试；恢复后重试成功 ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    let mode = 'missing'
    let appRequests = 0
    const validItems = [
      {
        questId: R4_INCOMPLETE_QUEST,
        questName: '悄然声息的双剑师',
        chapterId: 69,
        chapterTitle: '双剑师任务',
        lines: 3,
        beat: 3,
      },
    ]
    await context.route(`**${ctx.APPEARANCES_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() !== 'GET') {
        await route.continue()
        return
      }
      appRequests += 1
      if (mode === 'missing') {
        await r4FulfillJson(route, { version, total: 1, page: 1, items: validItems })
        return
      }
      if (mode === 'invalid') {
        await r4FulfillJson(route, { release: 'bad release!', version, total: 1, page: 1, items: validItems })
        return
      }
      await route.continue()
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenCharacterBrowser(ctx, page, { searchName: '隆沃尔德' })
      const catalogBefore = r4Requests(ctx, info, `/story/${release}/catalog.json`).length
      const manifestBefore = r4Requests(ctx, info, '/story/manifest.json').length
      await r4OpenAppearances(ctx, page, '隆沃尔德')
      await page.locator('[data-testid="appearance-error"]').waitFor({ state: 'visible', timeout: 12000 })
      await r4Sleep(120)
      const panel = page.locator('.appearance-panel')
      const errTitle = ctx.normalizeWhitespace(await page.locator('.appearance-error-title').innerText())
      const errDesc = ctx.normalizeWhitespace(await page.locator('.appearance-error-desc').innerText())
      ctx.check(
        errTitle === '出场任务加载失败' && errDesc.includes('invalid payload'),
        'A4：响应缺 release → 出场错误态「出场任务加载失败 / invalid payload」',
        JSON.stringify({ errTitle, errDesc }),
      )
      ctx.check(
        (await page.locator('.appearance-row-item').count()) === 0 &&
          (await panel.getAttribute('data-total')) === '0' &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="appearance-total"]').innerText()) === '出场任务未载入',
        'A4：缺 release 响应不渲染任何行；data-total=0 且 footer 显示「出场任务未载入」',
      )
      ctx.check(
        (await page.locator('[data-testid="appearance-retry"]').count()) === 1 &&
          (await page.locator('[data-testid="appearance-progress-reload"]').count()) === 0 &&
          (await page.locator('[data-testid="appearance-progress-exit"]').count()) === 0,
        'A4：普通错误仅提供「重新载入」按钮，不出现进度重载/退出按钮',
      )
      await r4Sleep(350)
      ctx.check(
        appRequests === 1 &&
          r4Requests(ctx, info, `/story/${release}/catalog.json`).length === catalogBefore &&
          r4Requests(ctx, info, '/story/manifest.json').length === manifestBefore,
        'A4：invalid payload 不自动重试、不触发目录重载（仅 1 次 GET）',
        JSON.stringify({ appRequests }),
      )
      /* 非法 release 的第二次重试 → 仍错误 */
      mode = 'invalid'
      const invalidRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'GET',
        { timeout: 15000 },
      )
      await page.locator('[data-testid="appearance-retry"]').click()
      await invalidRespP
      await r4Sleep(250)
      ctx.check(
        appRequests === 2 &&
          (await page.locator('[data-testid="appearance-error"]').isVisible()) &&
          (await page.locator('.appearance-row-item').count()) === 0,
        'A4：非法 release token 响应同样进入错误态且无行，不自动重试',
        JSON.stringify({ appRequests }),
      )
      /* 恢复合法响应：点重试加载真实 4 项 */
      mode = 'valid'
      const okRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'GET' && r.status() === 200,
        { timeout: 20000 },
      )
      await page.locator('[data-testid="appearance-retry"]').click()
      await okRespP
      await r4WaitAppearancesSettled(page)
      const rows = await r4ReadAppearanceRows(page)
      ctx.check(
        appRequests === 3 &&
          rows.length === 4 &&
          (await page.locator('[data-testid="appearance-error"]').count()) === 0 &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="appearance-total"]').innerText()) === '共 4 个出场任务',
        'A4：恢复合法响应后点「重新载入」成功显示 4 项（共 3 次 GET）',
        JSON.stringify({ appRequests, rows: rows.length }),
      )
      ctx.assertClean(info, 'task61 出场响应缺/非法 release 错误态')
    } finally {
      await context.close()
    }
  }
}

/* ========================================================================== */
/* 四轮 UI 公共辅助                                                            */
/* ========================================================================== */

const r4Sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

async function r4OpenCharacterBrowser(ctx, page, { searchName = null } = {}) {
  const entry = page.locator('.ex-char-entry[data-testid="character-entry"]')
  await entry.waitFor({ state: 'visible', timeout: 10000 })
  await ctx.waitCharactersResponse(page, () => entry.click())
  await ctx.waitCharactersSettled(page)
  if (searchName) {
    await ctx.waitCharactersResponse(page, async () => {
      await page.locator('.char-search-input').fill(searchName)
      await page.locator('.char-search-input').press('Enter')
    })
    await ctx.waitCharactersSettled(page)
  }
}

async function r4OpenAppearances(ctx, page, name) {
  const appearBtn = page.locator(
    `.char-row[data-char-name="${name}"] [data-testid="character-appearances"]`,
  )
  await appearBtn.waitFor({ state: 'visible', timeout: 10000 })
  await appearBtn.click()
  await page.locator('.appearance-panel[data-testid="appearance-panel"]').waitFor({
    state: 'visible',
    timeout: 10000,
  })
}

async function r4WaitAppearancesSettled(page, timeout = 15000) {
  await page.waitForFunction(
    () => {
      const panel = document.querySelector('.appearance-panel')
      if (!panel) return false
      if (document.querySelector('.appearance-loading')) return false
      return !!(
        document.querySelector('.appearance-row-item') ||
        document.querySelector('[data-testid="appearance-empty"]') ||
        document.querySelector('[data-testid="appearance-error"]') ||
        document.querySelector('[data-testid="appearance-progress-empty"]')
      )
    },
    null,
    { timeout },
  )
  await r4Sleep(90)
}

async function r4WaitAppearancesResponse(ctx, page, action, { methods = ['GET', 'POST'], status = null, timeout = 25000 } = {}) {
  const wanted = Array.isArray(methods) ? methods : [methods]
  const responsePromise = page.waitForResponse(
    (response) =>
      isR4AppearancesResponse(response) &&
      wanted.includes(response.request().method()) &&
      (status === null || response.status() === status),
    { timeout },
  )
  await action()
  const response = await responsePromise
  let body = null
  try {
    body = await response.json()
  } catch {
    body = null
  }
  await r4WaitAppearancesSettled(page).catch(() => {})
  return { response, body }
}

async function r4ReadAppearanceRows(page) {
  return page.locator('[data-testid="appearance-item"]').evaluateAll((els) =>
    els.map((button) => {
      const holder = button.closest('[data-order]') || button
      const text = (button.textContent || '').replace(/\s+/g, ' ').trim()
      return {
        order: Number(holder.getAttribute('data-order') || '0'),
        questId: Number(holder.getAttribute('data-quest-id') || '0'),
        beat: Number(holder.getAttribute('data-beat') || '-1'),
        chapterId: Number(holder.getAttribute('data-chapter-id') || '0'),
        text,
        aria: button.getAttribute('aria-label') || '',
        title: button.getAttribute('title') || '',
        orderText: (button.querySelector('.appearance-order')?.textContent || '').replace(/\s+/g, ' ').trim(),
        questName: (button.querySelector('.appearance-quest-name')?.textContent || '').trim(),
        questIdText: (button.querySelector('.appearance-quest-id')?.textContent || '').trim(),
        chapter: (button.querySelector('.appearance-chapter')?.textContent || '').replace(/\s+/g, ' ').trim(),
        lines: (button.querySelector('.appearance-lines')?.textContent || '').replace(/\s+/g, ' ').trim(),
        beatText: (button.querySelector('.appearance-beat')?.textContent || '').replace(/\s+/g, ' ').trim(),
      }
    }),
  )
}

async function r4OpenManager(ctx, page, { keyboard = false } = {}) {
  const openBtn = page.locator('[data-testid="progress-manager-open"]')
  await openBtn.waitFor({ state: 'visible', timeout: 10000 })
  if (keyboard) {
    await openBtn.focus()
    await page.keyboard.press('Enter')
  } else {
    await openBtn.click()
  }
  const dialog = page.locator('[data-testid="progress-manager"]')
  await dialog.waitFor({ state: 'visible', timeout: 10000 })
  await r4Sleep(160)
  return dialog
}

async function r4SetManagerFilter(page, value) {
  const input = page.locator('[data-testid="manager-filter"]')
  await input.waitFor({ state: 'visible', timeout: 8000 })
  await input.fill(value)
  await r4Sleep(180)
}

async function r4WaitManagerPrereqSettled(page, timeout = 12000) {
  await page.waitForFunction(
    () => {
      // 预览页不再渲染 manager-prereq-status（task-68 去重复文案），改为等待前置区结果落地；
      // 列表页仍保留唯一 manager-prereq-status。
      const markPreview = document.querySelector('[data-testid="manager-preview"][data-operation="mark"]')
      if (markPreview) {
        return Boolean(
          markPreview.querySelector(
            '[data-testid="manager-prereq-lead"], [data-testid="manager-prereq-empty"], [data-testid="manager-prereq"]',
          ),
        )
      }
      const el = document.querySelector('[data-testid="manager-prereq-status"]')
      if (!el) return true
      const text = (el.textContent || '').trim()
      return text.length > 0 && !text.includes('正在读取')
    },
    null,
    { timeout },
  )
  await r4Sleep(100)
}

async function r4ReadManagerRows(page) {
  return page.locator('[data-testid="manager-task"]').evaluateAll((els) =>
    els.map((el) => ({
      questId: Number(el.getAttribute('data-quest-id')),
      completed: el.getAttribute('data-completed') === 'true',
      chapterId: Number(el.getAttribute('data-chapter-id') || '0'),
      name: (el.querySelector('[data-testid="manager-task-name"]')?.textContent || '').trim(),
      status: (el.querySelector('[data-testid="manager-task-status"]')?.textContent || '').trim(),
      checked: Boolean(el.querySelector('[data-testid="manager-task-check"]')?.checked),
    })),
  )
}

async function r4PreviewPrereqs(page) {
  return page.locator('[data-testid="manager-prereq"]').evaluateAll((els) =>
    els.map((el) => ({
      questId: Number(el.getAttribute('data-quest-id')),
      name: (el.querySelector('.pm-task-name')?.textContent || '').trim(),
      checked: Boolean(el.querySelector('[data-testid="manager-prereq-check"]')?.checked),
    })),
  )
}

async function r4PreviewTaskIds(page) {
  return page
    .locator('[data-testid="manager-preview-task"]')
    .evaluateAll((els) => els.map((el) => Number(el.getAttribute('data-quest-id'))))
}

async function r4SelectManagerTask(page, questId, { keyboard = false } = {}) {
  const checkbox = page.locator(`[data-testid="manager-task-check"][data-quest-id="${questId}"]`)
  await checkbox.waitFor({ state: 'visible', timeout: 8000 })
  if (keyboard) {
    await checkbox.focus()
    await page.keyboard.press('Space')
  } else {
    await checkbox.click()
  }
  await r4Sleep(120)
}

async function r4OpenManagerPreview(ctx, page, operation = 'mark', { waitPrereq = true } = {}) {
  const testid = operation === 'mark' ? 'manager-preview' : 'manager-preview-unmark'
  await page.locator(`[data-testid="${testid}"]`).click()
  await page
    .locator(`[data-testid="manager-preview"][data-operation="${operation}"]`)
    .waitFor({ state: 'visible', timeout: 10000 })
  if (operation === 'mark' && waitPrereq) await r4WaitManagerPrereqSettled(page)
  await r4Sleep(100)
}

async function r4WaitManagerResult(page, expected, timeout = 10000) {
  await page.waitForFunction(
    (text) => (document.querySelector('[data-testid="manager-result"]')?.textContent || '').includes(text),
    expected,
    { timeout },
  )
  await r4Sleep(100)
}

async function r4StoredIds(ctx, page, release) {
  const stored = await ctx.getStoredJson(page, R4_PROGRESS_KEY)
  return {
    stored,
    ids: Array.isArray(stored.value?.byRelease?.[release]) ? stored.value.byRelease[release] : null,
    oldIds: Array.isArray(stored.value?.byRelease?.['old-release-e2e'])
      ? stored.value.byRelease['old-release-e2e']
      : null,
  }
}

async function r4CloseManager(ctx, page) {
  const dialog = page.locator('[data-testid="progress-manager"]')
  if ((await dialog.count()) === 0) return
  const closeBtn = page.locator('[data-testid="progress-manager-close"]')
  if ((await closeBtn.count()) > 0 && (await closeBtn.isVisible().catch(() => false))) {
    await closeBtn.click()
  } else {
    await page.keyboard.press('Escape')
  }
  await page.waitForFunction(() => !document.querySelector('[data-testid="progress-manager"]'), null, {
    timeout: 8000,
  })
  await r4Sleep(100)
}

/* ========================================================================== */
/* 四轮 UI：进度管理面板（批量预览/撤销/前置建议/同名分支/未知/缺包）            */
/* ========================================================================== */

async function runRound4ManagerUi(ctx, fixture) {
  console.log('\n  ── 四轮进度管理：筛选/多选/批量预览/仅本次撤销/同名分支/未知前置/缺包手选 ──')
  const { release, catalogOrder, questById } = fixture
  const catalogCount = catalogOrder.length
  const OLD_BUCKET = 'old-release-e2e'

  /* ---- M1：普通模式（无当前完成项，仅旧 release 桶）：默认不勾选、仅本次撤销、同名分支、未知、多选 ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(false, {
        [release]: [],
        [OLD_BUCKET]: [R4_INCOMPLETE_QUEST],
      }),
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenManager(ctx, page)
      await r4WaitManagerPrereqSettled(page)
      const dialog = page.locator('[data-testid="progress-manager"]')
      ctx.check(
        (await dialog.getAttribute('role')) === 'dialog' &&
          (await dialog.getAttribute('aria-modal')) === 'true' &&
          (await dialog.getAttribute('id')) === 'progress-manager-dialog',
        'M1：进度管理为 aria-modal 对话框（#progress-manager-dialog）',
      )
      ctx.check(
        (await dialog.getAttribute('data-completed-only')) === 'false' &&
          (await dialog.getAttribute('data-release')) === release,
        'M1：面板 data-completed-only=false / data-release=当前 release',
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="progress-manager-title"]').innerText()) === '进度管理',
        'M1：面板标题为「进度管理」',
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-scope"]').innerText()) === `共 ${catalogCount} 个任务`,
        'M1：普通模式范围文案=共 N 个任务',
        await page.locator('[data-testid="manager-scope"]').innerText(),
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-result-count"]').innerText()) === `共 ${catalogCount} 项`,
        'M1：普通模式结果计数=共 N 项',
        await page.locator('[data-testid="manager-result-count"]').innerText(),
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 0 项',
        'M1：初始已选 0 项',
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-prereq-status"]').innerText()).includes('前置数据已载入'),
        'M1：普通模式加载前置数据成功并提示默认不勾选',
        await page.locator('[data-testid="manager-prereq-status"]').innerText(),
      )
      let rows = await r4ReadManagerRows(page)
      ctx.check(rows.length === 80 && (await page.locator('[data-testid="manager-show-more"]').count()) === 1, 'M1：初始渲染 80 行并提供显示更多', String(rows.length))
      await page.locator('[data-testid="manager-show-more"]').click()
      await page.waitForFunction(() => document.querySelectorAll('[data-testid="manager-task"]').length === 160, null, {
        timeout: 8000,
      })
      ctx.check(true, 'M1：显示更多后渲染 160 行（+80）')

      /* 65638 → 前置建议 65637 默认未勾选；直接确认只标记 65638；仅本次撤销回滚且保留旧 release 桶 */
      await r4SetManagerFilter(page, '65638')
      rows = await r4ReadManagerRows(page)
      ctx.check(rows.length === 1 && rows[0].questId === R4_INCOMPLETE_QUEST && !rows[0].completed, 'M1：按 ID 筛选 65638 命中未完成行', JSON.stringify(rows))
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-result-count"]').innerText()) === `筛选结果 1 / 共 ${catalogCount} 项`,
        'M1：筛选后结果计数=筛选结果 1 / 共 N 项',
      )
      await r4SelectManagerTask(page, R4_INCOMPLETE_QUEST)
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 1 项',
        'M1：勾选后已选 1 项',
      )
      ctx.check(
        (await page.locator('[data-testid="manager-preview"]').isEnabled()) &&
          (await page.locator('[data-testid="manager-preview-unmark"]').isDisabled()),
        'M1：仅选未完成任务时「预览批量标记」可用、「预览批量撤销」禁用',
      )
      await r4OpenManagerPreview(ctx, page, 'mark')
      const preview = page.locator('[data-testid="manager-preview"][data-operation]')
      ctx.check((await preview.getAttribute('data-operation')) === 'mark', 'M1：预览 data-operation=mark')
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-preview-title"]').innerText()) === '确认批量标记',
        'M1：批量标记预览标题为「确认批量标记」',
      )
      ctx.check(
        JSON.stringify(await r4PreviewTaskIds(page)) === JSON.stringify([R4_INCOMPLETE_QUEST]),
        'M1：预览待标记任务为 [65638]',
      )
      let prereqs = await r4PreviewPrereqs(page)
      ctx.check(
        prereqs.length === 1 &&
          prereqs[0].questId === R4_QUEST &&
          prereqs[0].name === '如何加入双剑师行会' &&
          prereqs[0].checked === false,
        'M1：65638 的保守前置建议为 [65637 如何加入双剑师行会]，默认未勾选',
        JSON.stringify(prereqs),
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) === '确认标记 1 项',
        'M1：默认未勾选前置时确认按钮为「确认标记 1 项」',
        await page.locator('[data-testid="manager-confirm"]').innerText(),
      )
      await ctx.shot(page, 'r4-manager-preview-prereq')
      await page.locator('[data-testid="manager-confirm"]').click()
      await r4WaitManagerResult(page, '已标记完成 1 项任务')
      let state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([R4_INCOMPLETE_QUEST]) &&
          JSON.stringify(state.oldIds) === JSON.stringify([R4_INCOMPLETE_QUEST]),
        'M1：确认未勾选前置只标记 65638；旧 release 桶不受影响',
        JSON.stringify({ current: state.ids, old: state.oldIds }),
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-result"]').innerText()).includes('已标记完成 1 项任务') &&
          (await page.locator('[data-testid="manager-undo-batch"]').count()) === 1,
        'M1：结果区显示已标记 1 项并提供「仅撤销本次批量操作」',
      )
      await page.locator('[data-testid="manager-undo-batch"]').click()
      await r4WaitManagerResult(page, '已撤销本次批量操作')
      state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([]) && JSON.stringify(state.oldIds) === JSON.stringify([R4_INCOMPLETE_QUEST]),
        'M1：仅本次撤销回滚 65638；旧 release 桶仍保留',
        JSON.stringify(state.stored.raw),
      )
      ctx.check((await page.locator('[data-testid="manager-undo-batch"]').count()) === 0, 'M1：撤销本次批次后撤销按钮消失')

      /* 同名 OR 分支 65564：建议仅共同前置 65575（不按同名合并/不列分支任务）；取消预览后重新默认未勾选 */
      await r4SetManagerFilter(page, '65564')
      rows = await r4ReadManagerRows(page)
      ctx.check(rows.length === 1 && rows[0].questId === R4_SAME_NAME_BRANCH_QUEST, 'M1：按 ID 筛选 65564 命中', JSON.stringify(rows))
      await r4SelectManagerTask(page, R4_SAME_NAME_BRANCH_QUEST)
      await r4OpenManagerPreview(ctx, page, 'mark')
      prereqs = await r4PreviewPrereqs(page)
      ctx.check(
        prereqs.length === 1 && prereqs[0].questId === 65575 && prereqs[0].name === '欢迎来到森林之都' && prereqs[0].checked === false,
        'M1：同名 OR 分支 65564 的保守建议仅为共同前置 [65575 欢迎来到森林之都]，默认未勾选',
        JSON.stringify(prereqs),
      )
      ctx.check(
        !prereqs.some((item) => R4_SAME_NAME_BRANCH_IDS.includes(item.questId)),
        'M1：同名分支 65564 的建议不包含 65621/65659/65660（不按名称合并/不猜测分支）',
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) === '确认标记 1 项',
        'M1：65564 预览默认确认仅 1 项',
      )
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('[data-testid="manager-preview-title"]'), null, {
        timeout: 8000,
      })
      ctx.check(
        (await page.locator('[data-testid="manager-list"]').isVisible()) &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 1 项',
        'M1：Esc 预览返回列表，保留已选 1 项',
      )
      await r4OpenManagerPreview(ctx, page, 'mark')
      prereqs = await r4PreviewPrereqs(page)
      ctx.check(
        prereqs.length === 1 && prereqs[0].questId === 65575 && prereqs[0].checked === false,
        'M1：重新进入预览时前置建议再次全部默认未勾选',
      )
      await page.locator('[data-testid="manager-prereq-check"][data-quest-id="65575"]').click()
      await r4Sleep(120)
      prereqs = await r4PreviewPrereqs(page)
      ctx.check(prereqs[0].checked === true, 'M1：显式勾选前置 65575 后复选框为选中')
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) === '确认标记 2 项',
        'M1：勾选前置后确认按钮变为「确认标记 2 项」',
        await page.locator('[data-testid="manager-confirm"]').innerText(),
      )
      await ctx.shot(page, 'r4-manager-same-name-preview')
      await page.locator('[data-testid="manager-confirm"]').click()
      await r4WaitManagerResult(page, '已标记完成 2 项任务')
      state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([R4_SAME_NAME_BRANCH_QUEST, 65575]) &&
          !state.ids.some((id) => R4_SAME_NAME_BRANCH_IDS.includes(id)),
        'M1：确认后仅标记 65564 与勾选前置 65575；未标记任何同名分支',
        JSON.stringify(state.ids),
      )
      await page.locator('[data-testid="manager-undo-batch"]').click()
      await r4WaitManagerResult(page, '已撤销本次批量操作')
      state = await r4StoredIds(ctx, page, release)
      ctx.check(JSON.stringify(state.ids) === JSON.stringify([]), 'M1：65564 批次仅本次撤销回空', JSON.stringify(state.ids))

      /* 未知前置 68779：无建议、不采用已知部分 68837；提示不明确；可显式手选/直接确认 */
      await r4SetManagerFilter(page, '68779')
      rows = await r4ReadManagerRows(page)
      ctx.check(rows.length === 1 && rows[0].questId === R4_UNKNOWN_QUEST, 'M1：筛选 68779 命中')
      await r4SelectManagerTask(page, R4_UNKNOWN_QUEST)
      await r4OpenManagerPreview(ctx, page, 'mark')
      prereqs = await r4PreviewPrereqs(page)
      ctx.check(prereqs.length === 0, 'M1：unknown=true 的 68779 不产生任何前置建议（不采用已知 all [68837]）', JSON.stringify(prereqs))
      ctx.check((await page.locator('[data-testid="manager-prereq-empty"]').count()) === 1, 'M1：68779 预览显示无额外保守前置空态')
      const unknownNote = ctx.normalizeWhitespace(
        await page.locator('[data-testid="manager-prereq-note"]').innerText().catch(() => ''),
      )
      const unknownEmptyText = ctx.normalizeWhitespace(
        await page.locator('[data-testid="manager-prereq-empty"]').innerText(),
      )
      ctx.check(
        (unknownNote.includes('不明确') || unknownNote.includes('停止') || unknownEmptyText.includes('不明确')) &&
          !unknownEmptyText.includes('没有需要额外勾选'),
        'M1：68779 预览明确提示未知/不明确并停止展开',
        JSON.stringify({ note: unknownNote, empty: unknownEmptyText }),
      )
      ctx.check(
        (await page.locator('[data-testid="manager-prereq"][data-quest-id="68837"]').count()) === 0 &&
          !(await page.locator('[data-testid="manager-prereq-options"]').innerText().catch(() => '')).includes('68837'),
        'M1：68779 预览不出现已知部分 68837 的建议',
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) === '确认标记 1 项',
        'M1：68779 未知前置时可仅确认手选任务 1 项',
      )
      await page.locator('[data-testid="manager-confirm"]').click()
      await r4WaitManagerResult(page, '已标记完成 1 项任务')
      state = await r4StoredIds(ctx, page, release)
      ctx.check(JSON.stringify(state.ids) === JSON.stringify([R4_UNKNOWN_QUEST]), 'M1：68779 显式确认只标记自身（不猜测前置）', JSON.stringify(state.ids))
      await page.locator('[data-testid="manager-undo-batch"]').click()
      await r4WaitManagerResult(page, '已撤销本次批量操作')

      /* 跨筛选多选 [65638,65646]：建议并集扣除已选/已完成 = [65637,65640] */
      await r4SetManagerFilter(page, '65638')
      await r4SelectManagerTask(page, R4_INCOMPLETE_QUEST)
      await r4SetManagerFilter(page, '65646')
      await r4SelectManagerTask(page, 65646)
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 2 项',
        'M1：跨筛选保留选择（已选 2 项）',
      )
      await r4OpenManagerPreview(ctx, page, 'mark')
      ctx.check(
        JSON.stringify(await r4PreviewTaskIds(page)) === JSON.stringify([R4_INCOMPLETE_QUEST, 65646]),
        'M1：预览待标记任务为 [65638,65646]',
      )
      prereqs = await r4PreviewPrereqs(page)
      ctx.check(
        JSON.stringify(prereqs.map((item) => item.questId)) === JSON.stringify([R4_QUEST, 65640]) &&
          prereqs.every((item) => item.name && item.checked === false),
        'M1：多选 [65638,65646] 的保守建议并集并扣除已选为 [65637,65640]，默认未勾选',
        JSON.stringify(prereqs),
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) === '确认标记 2 项',
        'M1：多选默认确认 2 项',
      )
      await page.locator('[data-testid="manager-confirm"]').click()
      await r4WaitManagerResult(page, '已标记完成 2 项任务')
      state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([R4_INCOMPLETE_QUEST, 65646]),
        'M1：多选默认未勾选前置时只标记所选 [65638,65646]',
        JSON.stringify(state.ids),
      )
      await page.locator('[data-testid="manager-undo-batch"]').click()
      await r4WaitManagerResult(page, '已撤销本次批量操作')

      /* 筛选/全选/清空选择 */
      await r4SetManagerFilter(page, '如何加入双剑师行会')
      rows = await r4ReadManagerRows(page)
      ctx.check(rows.length === 1 && rows[0].questId === R4_QUEST, 'M1：按任务名筛选命中 65637', JSON.stringify(rows))
      await page.locator('[data-testid="manager-select-all"]').click()
      await r4Sleep(120)
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 1 项',
        'M1：全选当前筛选结果=已选 1 项',
      )
      await page.locator('[data-testid="manager-clear-selection"]').click()
      await r4Sleep(120)
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 0 项',
        'M1：清空选择后已选 0 项',
      )
      await page.locator('[data-testid="manager-filter-clear"]').click()
      await r4Sleep(150)
      ctx.check((await page.locator('[data-testid="manager-filter"]').inputValue()) === '', 'M1：清除筛选后输入框为空')
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-result-count"]').innerText()) === `共 ${catalogCount} 项`,
        'M1：清除筛选后恢复共 N 项',
      )
      await ctx.shot(page, 'r4-manager-list')
      await r4CloseManager(ctx, page)
      ctx.check(
        (await page.locator('[data-testid="progress-manager"]').count()) === 0 &&
          (await ctx.activeElementInfo(page)).testid === 'progress-manager-open',
        'M1：关闭面板后卸载并回焦「管理进度」入口',
      )
      ctx.assertClean(info, 'task61 进度管理普通批量/前置/撤销')
    } finally {
      await context.close()
    }
  }

  /* ---- M2：已有完成项保护 + 批量撤销 + 已完成前置不再建议 + 仅本次撤销保留旧完成项 ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(false, {
        [release]: [R4_QUEST],
        [OLD_BUCKET]: [R4_INCOMPLETE_QUEST],
      }),
    })
    const { page, info } = await ctx.newTestPage(context)
    let dialog = null
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      dialog = await r4OpenManager(ctx, page)
      await r4WaitManagerPrereqSettled(page)
      await r4SetManagerFilter(page, '65637')
      let rows = await r4ReadManagerRows(page)
      ctx.check(rows.length === 1 && rows[0].questId === R4_QUEST && rows[0].completed === true, 'M2：65637 已完成状态在列表正确显示', JSON.stringify(rows))
      await r4SelectManagerTask(page, R4_QUEST)
      ctx.check(
        (await page.locator('[data-testid="manager-preview"]').isDisabled()) &&
          (await page.locator('[data-testid="manager-preview-unmark"]').isEnabled()),
        'M2：选中已完成项时仅「预览批量撤销」可用',
      )
      await r4OpenManagerPreview(ctx, page, 'unmark')
      ctx.check(
        (await page.locator('[data-testid="manager-preview"][data-operation]').getAttribute('data-operation')) === 'unmark' &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-preview-title"]').innerText()) === '确认批量撤销',
        'M2：批量撤销预览 data-operation=unmark / 标题「确认批量撤销」',
      )
      ctx.check(
        JSON.stringify(await r4PreviewTaskIds(page)) === JSON.stringify([R4_QUEST]) &&
          (await page.locator('[data-testid="manager-prereq-options"]').count()) === 0,
        'M2：批量撤销预览仅列待撤销 65637，不显示前置建议区',
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) === '确认撤销 1 项',
        'M2：批量撤销确认按钮为「确认撤销 1 项」',
      )
      await page.locator('[data-testid="manager-confirm"]').click()
      await r4WaitManagerResult(page, '已撤销 1 项任务的完成标记')
      let state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([]) &&
          JSON.stringify(state.oldIds) === JSON.stringify([R4_INCOMPLETE_QUEST]),
        'M2：批量撤销仅取消 65637，旧 release 桶不动',
        JSON.stringify(state.stored.raw),
      )
      await page.locator('[data-testid="manager-undo-batch"]').click()
      await r4WaitManagerResult(page, '已撤销本次批量操作')
      state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([R4_QUEST]) &&
          JSON.stringify(state.oldIds) === JSON.stringify([R4_INCOMPLETE_QUEST]),
        'M2：批量撤销后「仅撤销本次批量操作」可恢复 65637',
        JSON.stringify(state.stored.raw),
      )

      /* 已完成的 65637 不再作为 65638 的前置建议 */
      await r4SetManagerFilter(page, '65638')
      await r4SelectManagerTask(page, R4_INCOMPLETE_QUEST)
      await r4OpenManagerPreview(ctx, page, 'mark')
      const prereqs = await r4PreviewPrereqs(page)
      ctx.check(prereqs.length === 0, 'M2：已完成的前置 65637 不再作为 65638 的建议，默认只标记 1 项', JSON.stringify(prereqs))
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) === '确认标记 1 项',
        'M2：65638 预览确认仅 1 项',
      )
      await page.locator('[data-testid="manager-confirm"]').click()
      await r4WaitManagerResult(page, '已标记完成 1 项任务')
      state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([R4_QUEST, R4_INCOMPLETE_QUEST]),
        'M2：标记 65638 后当前完成集为 [65637,65638]',
        JSON.stringify(state.ids),
      )
      await page.locator('[data-testid="manager-undo-batch"]').click()
      await r4WaitManagerResult(page, '已撤销本次批量操作')
      state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([R4_QUEST]) &&
          JSON.stringify(state.oldIds) === JSON.stringify([R4_INCOMPLETE_QUEST]),
        'M2：仅本次撤销只回滚 65638，批次前已完成的 65637 保留',
        JSON.stringify(state.ids),
      )
      await r4CloseManager(ctx, page)
      ctx.assertClean(info, 'task61 进度管理批量撤销与既有完成项保护')
    } finally {
      await context.close()
    }
  }

  /* ---- M3：无前置包（404）/坏包（非法 JSON）：手选仍可批量标记，提示 missing/invalid ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    let prereqMode = 'missing'
    let prereqRequests = 0
    await context.route('**/story/prerequisites/*', async (route) => {
      prereqRequests += 1
      if (prereqMode === 'missing') {
        await route.fulfill({ status: 404, contentType: 'text/plain; charset=utf-8', body: 'prerequisites not found (test)' })
        return
      }
      await route.fulfill({ status: 200, contentType: 'application/json; charset=utf-8', body: '{"release": broken-json' })
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenManager(ctx, page)
      await r4WaitManagerPrereqSettled(page)
      const missingStatus = ctx.normalizeWhitespace(await page.locator('[data-testid="manager-prereq-status"]').innerText())
      ctx.check(missingStatus.includes('未找到前置数据'), 'M3：前置包 404 → 面板提示「未找到前置数据」', missingStatus)
      await r4SetManagerFilter(page, '65638')
      await r4SelectManagerTask(page, R4_INCOMPLETE_QUEST)
      await r4OpenManagerPreview(ctx, page, 'mark')
      ctx.check(
        (await r4PreviewPrereqs(page)).length === 0 &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-prereq-empty"]').innerText()).includes('未找到前置数据'),
        'M3：无前置包时预览无建议并提示未找到前置数据',
        await page.locator('[data-testid="manager-prereq-empty"]').innerText(),
      )
      await page.locator('[data-testid="manager-confirm"]').click()
      await r4WaitManagerResult(page, '已标记完成 1 项任务')
      let state = await r4StoredIds(ctx, page, release)
      ctx.check(JSON.stringify(state.ids) === JSON.stringify([R4_INCOMPLETE_QUEST]), 'M3：无包时仍可手动选择并批量标记 65638', JSON.stringify(state.ids))
      await page.locator('[data-testid="manager-undo-batch"]').click()
      await r4WaitManagerResult(page, '已撤销本次批量操作')
      await r4CloseManager(ctx, page)

      prereqMode = 'invalid'
      await r4OpenManager(ctx, page)
      await r4WaitManagerPrereqSettled(page)
      const invalidStatus = ctx.normalizeWhitespace(await page.locator('[data-testid="manager-prereq-status"]').innerText())
      ctx.check(invalidStatus.includes('格式异常'), 'M3：坏前置包 → 面板提示格式异常并忽略', invalidStatus)
      await r4SetManagerFilter(page, '65638')
      await r4SelectManagerTask(page, R4_INCOMPLETE_QUEST)
      await r4OpenManagerPreview(ctx, page, 'mark')
      ctx.check(
        (await r4PreviewPrereqs(page)).length === 0 &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-prereq-empty"]').innerText()).includes('前置数据不可用'),
        'M3：坏前置包时预览无建议并提示不可用，不阻塞手选',
        await page.locator('[data-testid="manager-prereq-empty"]').innerText(),
      )
      await page.locator('[data-testid="manager-confirm"]').click()
      await r4WaitManagerResult(page, '已标记完成 1 项任务')
      state = await r4StoredIds(ctx, page, release)
      ctx.check(JSON.stringify(state.ids) === JSON.stringify([R4_INCOMPLETE_QUEST]), 'M3：坏包时仍可手动批量标记 65638', JSON.stringify(state.ids))
      await page.locator('[data-testid="manager-undo-batch"]').click()
      await r4WaitManagerResult(page, '已撤销本次批量操作')
      ctx.check(prereqRequests >= 2, 'M3：每次打开面板按当前 release 读取前置包（404/坏包各一次）', String(prereqRequests))
      ctx.assertClean(info, 'task61 无包/坏包前置手选', [/Failed to load resource: the server responded with a status of 404/i])
    } finally {
      await context.close()
    }
  }

  /* ---- M4：真实大图 70914/70343（深层 unknown 闭包）+ 全选 5215 预览耗时/不冻结（task-67/task-68/task-69） ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(false, {
        [release]: [],
        [OLD_BUCKET]: [R4_INCOMPLETE_QUEST],
      }),
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      const LEAD = '以下是开始前必须先完成的任务；默认不勾选，勾选后才会随本次一并标记。'
      const UNKNOWN_NOTE = '部分前置关系还不明确，可能还有未列出的前置，这里不继续猜测。需要的话可在任务列表中手动选择。'
      const PREREQ_OVERFLOW = '仅显示前 200 项前置任务；未显示的不会自动勾选。'
      const EXPECT_FIRST5 = [
        [66049, '青叶的思考'],
        [69392, '花蜜之路'],
        [66245, '另类的招呼'],
        [66246, '诱人的特产'],
        [66251, '初次接触'],
      ]
      const EXPECT_IDX200 = [67116, '前往伊修加德']
      const previewPrereqInfo = async () => {
        const rows = await r4PreviewPrereqs(page)
        return {
          rows,
          ids: rows.map((row) => row.questId),
          lead: await page.locator('[data-testid="manager-prereq-lead"]').innerText().catch(() => ''),
          note: await page.locator('[data-testid="manager-prereq-note"]').innerText().catch(() => ''),
          heading: await page.locator('#pm-prereq-title').innerText().catch(() => ''),
          overflow: await page.locator('[data-testid="manager-preview"] .pm-more-hint').allInnerTexts(),
          pills: await page.locator('[data-testid="manager-preview"] .pm-suggest-pill').allInnerTexts(),
        }
      }
      const assertLargeGraph = async (qid) => {
        const expectedName = fixture.questById.get(qid)?.name || ''
        await r4SetManagerFilter(page, String(qid))
        let rows = await r4ReadManagerRows(page)
        ctx.check(rows.length === 1 && rows[0].questId === qid, `M4：筛选 ${qid} 命中真实任务行`, JSON.stringify(rows))
        await r4SelectManagerTask(page, qid)
        const started = Date.now()
        await page.locator('[data-testid="manager-preview"]').click()
        await page
          .locator('[data-testid="manager-preview"][data-operation="mark"]')
          .waitFor({ state: 'visible', timeout: 5000 })
        await page.waitForFunction(
          () => document.querySelectorAll('[data-testid="manager-prereq"]').length === 200,
          null,
          { timeout: 5000 },
        )
        const elapsed = Date.now() - started
        ctx.check(
          elapsed < 2000,
          `M4：${qid} 打开预览在 2000ms 内可见且前置 200 行已渲染（不冻结）`,
          `${elapsed}ms`,
        )
        ctx.check(
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-preview-title"]').innerText()) === '确认批量标记' &&
            JSON.stringify(await r4PreviewTaskIds(page)) === JSON.stringify([qid]) &&
            ctx.normalizeWhitespace(await page.locator('[data-testid="manager-preview"] .pm-preview-summary').innerText()) ===
              '将标记所选的 1 项未完成任务。',
          `M4：${qid} 预览标题/待标记任务/summary 正确（无 0 项冗余文案）`,
          JSON.stringify(await r4PreviewTaskIds(page)),
        )
        const info = await previewPrereqInfo()
        ctx.check(
          info.rows.length === 200 &&
            info.ids.slice(0, 5).every(
              (id, index) => id === EXPECT_FIRST5[index][0] && info.rows[index].name === EXPECT_FIRST5[index][1],
            ) &&
            info.ids[199] === EXPECT_IDX200[0] &&
            info.rows[199].name === EXPECT_IDX200[1],
          `M4：${qid} 建议按目录顺序取真实闭包前 200 项（首项 66049 青叶的思考、第 200 项 67116 前往伊修加德）`,
          JSON.stringify({ first5: info.rows.slice(0, 5), last: info.rows[199] }),
        )
        ctx.check(
          info.rows.every((row) => row.checked === false),
          `M4：${qid} 的 200 条可见前置建议默认全部未勾选`,
          JSON.stringify(info.rows.filter((row) => row.checked).slice(0, 3)),
        )
        ctx.check(
          ctx.normalizeWhitespace(info.heading) === '需要先完成的前置任务' &&
            ctx.normalizeWhitespace(info.lead) === LEAD &&
            ctx.normalizeWhitespace(info.note) === UNKNOWN_NOTE &&
            info.pills.length === 200 &&
            info.pills.every((text) => text.trim() === '前置'),
          `M4：${qid} 前置区标题/lead/未知说明/前置 pill 为自然语言新文案`,
          JSON.stringify({ heading: info.heading, lead: info.lead, note: info.note, pills: info.pills.length }),
        )
        ctx.check(
          info.overflow.length === 1 && ctx.normalizeWhitespace(info.overflow[0]) === PREREQ_OVERFLOW,
          `M4：${qid} 仅显示前 200 项前置并给出溢出提示`,
          JSON.stringify(info.overflow),
        )
        ctx.check(
          (await page.locator('[data-testid="manager-prereq-empty"]').count()) === 0 &&
            (await page.locator('[data-testid="manager-preview"] [data-testid="manager-prereq-status"]').count()) === 0 &&
            (await page.locator('[data-testid="manager-preview"] [data-testid="manager-prereq-options"]').count()) === 1,
          `M4：${qid} 有建议时不渲染空态/重复 status；预览内无 manager-prereq-status`,
        )
        ctx.check(
          !info.ids.includes(67117) &&
            (await page.locator('[data-testid="manager-prereq"][data-quest-id="67117"]').count()) === 0 &&
            (await page.locator('[data-testid="manager-error"]').count()) === 0,
          `M4：${qid} 隐藏的第 201 项（67117）不渲染且无 manager-error`,
        )
        ctx.check(
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) === '确认标记 1 项' &&
            (await page.locator('.pm-foot-hint').count()) === 0,
          `M4：${qid} 默认确认只标记选中 1 项，未勾选前置时不显示 foot hint`,
          await page.locator('[data-testid="manager-confirm"]').innerText(),
        )
        return { elapsed, expectedName }
      }

      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenManager(ctx, page)
      await r4WaitManagerPrereqSettled(page)
      const prereqBefore = r4Requests(ctx, info, `/story/prerequisites/${release}.json`).length
      ctx.check(prereqBefore === 1, 'M4：打开管理器仅读取 1 次前置包', String(prereqBefore))

      await assertLargeGraph(70914)
      await ctx.shot(page, 'r4-manager-large-70914')
      /* 勾选首个前置：确认数+1、foot hint 自然语言；取消勾选恢复 1 项 */
      await page.locator('[data-testid="manager-prereq-check"]').first().click()
      await r4Sleep(160)
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) === '确认标记 2 项' &&
          ctx.normalizeWhitespace(await page.locator('.pm-foot-hint').innerText()) === '将一并标记已勾选的 1 项前置任务。',
        'M4：70914 勾选 1 个前置后确认数=2 并显示 foot hint；不自动勾选其余 199 项',
        JSON.stringify({
          confirm: await page.locator('[data-testid="manager-confirm"]').innerText(),
          hint: await page.locator('.pm-foot-hint').innerText().catch(() => ''),
        }),
      )
      await page.locator('[data-testid="manager-prereq-check"]').first().click()
      await r4Sleep(160)
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) === '确认标记 1 项' &&
          (await page.locator('.pm-foot-hint').count()) === 0,
        'M4：70914 取消勾选后确认数恢复 1 项且 foot hint 消失',
      )
      await page.locator('[data-testid="manager-cancel"]').click()
      await page.waitForFunction(() => !document.querySelector('[data-testid="manager-preview-title"]'), null, {
        timeout: 5000,
      })
      await r4Sleep(140)
      ctx.check(
        (await page.locator('[data-testid="manager-list"]').isVisible()) &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 1 项',
        'M4：70914 预览取消返回列表并保留已选 1 项',
      )
      await page.locator('[data-testid="manager-clear-selection"]').click()
      await r4Sleep(140)

      await assertLargeGraph(70343)
      await ctx.shot(page, 'r4-manager-large-70343')
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('[data-testid="manager-preview-title"]'), null, {
        timeout: 5000,
      })
      await r4Sleep(150)
      ctx.check(
        (await page.locator('[data-testid="manager-list"]').isVisible()) &&
          (await ctx.activeElementInfo(page)).testid === 'manager-preview' &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 1 项',
        'M4：70343 预览 Esc 返回列表、回焦触发按钮并保留已选 1 项',
        JSON.stringify(await ctx.activeElementInfo(page)),
      )
      await page.locator('[data-testid="manager-clear-selection"]').click()
      await page.locator('[data-testid="manager-filter-clear"]').click()
      await r4Sleep(180)

      /* 全选 5215 → 打开预览耗时/不冻结（不确认写入） */
      const selectAllStart = Date.now()
      await page.locator('[data-testid="manager-select-all"]').click()
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="manager-selected-count"]')?.textContent || '').includes('已选 5215 项'),
        null,
        { timeout: 8000 },
      )
      const selectAllMs = Date.now() - selectAllStart
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 5215 项' &&
          selectAllMs < 5000,
        'M4：全选当前筛选=已选 5215 项（2,000ms 级完成，不冻结）',
        `${selectAllMs}ms`,
      )
      const previewAllStart = Date.now()
      await page.locator('[data-testid="manager-preview"]').click()
      await page
        .locator('[data-testid="manager-preview"][data-operation="mark"]')
        .waitFor({ state: 'visible', timeout: 5000 })
      await page.waitForFunction(
        () => document.querySelectorAll('[data-testid="manager-preview-task"]').length === 200,
        null,
        { timeout: 5000 },
      )
      const previewAllMs = Date.now() - previewAllStart
      ctx.check(
        previewAllMs < 2000,
        'M4：全选 5215 后打开预览在 2000ms 内可见且完成渲染（不冻结）',
        `${previewAllMs}ms`,
      )
      const previewTaskIds = await r4PreviewTaskIds(page)
      const previewText = ctx.normalizeWhitespace(await page.locator('[data-testid="manager-preview"]').innerText())
      ctx.check(
        previewTaskIds.length === 200 &&
          previewTaskIds[0] === fixture.catalogOrder[0] &&
          previewTaskIds[199] === fixture.catalogOrder[199],
        'M4：全选预览仅渲染前 200 行待标记任务（首行/第 200 行为目录前 200 项首末项）',
        JSON.stringify({ count: previewTaskIds.length, first: previewTaskIds[0], last: previewTaskIds[199] }),
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-preview"] .pm-preview-summary').innerText()) ===
          '将标记所选的 5215 项未完成任务。' &&
          previewText.includes('仅显示前 200 项，确认时仍会处理全部 5215 项。') &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) ===
            '确认标记 5215 项' &&
          (await page.locator('.pm-foot-hint').count()) === 0,
        'M4：全选预览 summary/待标记溢出提示/确认按钮=5215 项，无重复 foot hint',
        JSON.stringify({
          summary: await page.locator('[data-testid="manager-preview"] .pm-preview-summary').innerText(),
          confirm: await page.locator('[data-testid="manager-confirm"]').innerText(),
        }),
      )
      ctx.check(
        (await page.locator('[data-testid="manager-prereq"]').count()) === 0 &&
          (await page.locator('[data-testid="manager-prereq-lead"]').count()) === 0 &&
          (await page.locator('[data-testid="manager-prereq-note"]').count()) === 0 &&
          (await page.locator('[data-testid="manager-prereq-options"]').count()) === 0 &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-prereq-empty"]').innerText()) ===
            '没有需要额外勾选的前置任务。',
        'M4：全选 5215 预置空建议早退：无前置行/lead/note，仅空态「没有需要额外勾选的前置任务。」',
        await page.locator('[data-testid="manager-prereq-empty"]').innerText().catch(() => ''),
      )
      ctx.check(
        r4Requests(ctx, info, `/story/prerequisites/${release}.json`).length === prereqBefore,
        'M4：全选/大图预览不新增前置包请求（仅打开管理器时 1 次）',
        String(r4Requests(ctx, info, `/story/prerequisites/${release}.json`).length),
      )
      await ctx.shot(page, 'r4-manager-select-all-preview')
      const cancelStart = Date.now()
      await page.locator('[data-testid="manager-cancel"]').click()
      await page.waitForFunction(() => !document.querySelector('[data-testid="manager-preview-title"]'), null, {
        timeout: 5000,
      })
      const cancelMs = Date.now() - cancelStart
      await r4Sleep(140)
      ctx.check(
        cancelMs < 2000 &&
          (await page.locator('[data-testid="manager-list"]').isVisible()) &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 5215 项',
        'M4：全选预览取消返回列表在 2000ms 内完成（不冻结），仍保留已选 5215 项',
        `${cancelMs}ms`,
      )
      await page.locator('[data-testid="manager-clear-selection"]').click()
      await r4Sleep(150)
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 0 项',
        'M4：清空选择后已选 0 项',
      )
      const state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([]) &&
          JSON.stringify(state.oldIds) === JSON.stringify([R4_INCOMPLETE_QUEST]),
        'M4：全选预览/取消未写入任何进度（当前 []、旧 release 桶不动）',
        JSON.stringify(state.stored.raw),
      )
      await r4CloseManager(ctx, page)
      ctx.assertClean(info, 'task61 真实大图与全选 5215 预览')
    } finally {
      await context.close()
    }
  }

  /* ---- M5：组合态 Esc（isComposing / keyCode 229 / Process）不关闭列表与预览（task-67/task-68/task-69） ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    const { page, info } = await ctx.newTestPage(context)
    try {
      const dispatchKey = (selector, init) =>
        page.evaluate(
          ({ selector, init }) => {
            const target = selector === 'body' ? document.body : document.querySelector(selector)
            if (!target) return { missing: true }
            const event = new KeyboardEvent('keydown', {
              key: init.key || 'Escape',
              code: init.code || 'Escape',
              bubbles: true,
              cancelable: true,
              isComposing: init.isComposing === true,
              keyCode: init.keyCode === undefined ? 27 : init.keyCode,
              which: init.keyCode === undefined ? 27 : init.keyCode,
            })
            target.dispatchEvent(event)
            return {
              keyCode: event.keyCode,
              which: event.which,
              isComposing: event.isComposing,
              key: event.key,
            }
          },
          { selector, init },
        )
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenManager(ctx, page)
      await r4WaitManagerPrereqSettled(page)
      await page.locator('[data-testid="manager-filter"]').focus()
      const ev1 = await dispatchKey('[data-testid="manager-filter"]', { isComposing: true })
      await r4Sleep(250)
      ctx.check(
        (await page.locator('[data-testid="progress-manager"]').isVisible()) &&
          (await ctx.activeElementInfo(page)).testid === 'manager-filter',
        'M5：列表筛选框输入法组合态 Esc（isComposing=true）不关闭面板、焦点保持',
        JSON.stringify(ev1),
      )
      const ev2 = await dispatchKey('[data-testid="manager-filter"]', { isComposing: false, keyCode: 229 })
      await r4Sleep(250)
      ctx.check(
        (await page.locator('[data-testid="progress-manager"]').isVisible()) &&
          ev2.keyCode === 229 &&
          (await page.locator('[data-testid="manager-filter"]').isVisible()),
        'M5：列表 keyCode 229 Esc（isComposing=false）不关闭面板',
        JSON.stringify(ev2),
      )
      const ev3 = await dispatchKey('body', { key: 'Process', code: 'Process', keyCode: 229, isComposing: true })
      await r4Sleep(250)
      ctx.check(
        (await page.locator('[data-testid="progress-manager"]').isVisible()) &&
          ev3.key === 'Process' &&
          ev3.keyCode === 229,
        'M5：window 层 Process/keyCode 229 组合键不关闭面板',
        JSON.stringify(ev3),
      )
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('[data-testid="progress-manager"]'), null, {
        timeout: 8000,
      })
      await r4Sleep(160)
      ctx.check(
        (await ctx.activeElementInfo(page)).testid === 'progress-manager-open',
        'M5：组合态事件后真实 Esc 仍正常关闭面板并回焦入口',
        JSON.stringify(await ctx.activeElementInfo(page)),
      )

      /* 预览层：组合态 Esc / 229 不返回列表；真实 Esc 才返回并回焦触发按钮 */
      await r4OpenManager(ctx, page)
      await r4WaitManagerPrereqSettled(page)
      await r4SetManagerFilter(page, '65638')
      await r4SelectManagerTask(page, R4_INCOMPLETE_QUEST)
      await r4OpenManagerPreview(ctx, page, 'mark')
      const pv1 = await dispatchKey('[data-testid="manager-preview-title"]', { isComposing: true })
      await r4Sleep(250)
      ctx.check(
        (await page.locator('[data-testid="manager-preview"][data-operation="mark"]').isVisible()) &&
          (await page.locator('[data-testid="manager-preview-title"]').count()) === 1 &&
          pv1.isComposing === true,
        'M5：预览中输入法组合态 Esc（isComposing=true）不返回列表/不关闭',
        JSON.stringify(pv1),
      )
      const pv2 = await dispatchKey('[data-testid="manager-preview"]', { isComposing: false, keyCode: 229 })
      await r4Sleep(250)
      ctx.check(
        (await page.locator('[data-testid="manager-preview"][data-operation="mark"]').isVisible()) &&
          (await page.locator('[data-testid="manager-preview-title"]').count()) === 1 &&
          pv2.keyCode === 229,
        'M5：预览中 keyCode 229 Esc（isComposing=false）不返回列表/不关闭',
        JSON.stringify(pv2),
      )
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('[data-testid="manager-preview-title"]'), null, {
        timeout: 5000,
      })
      await r4Sleep(160)
      ctx.check(
        (await page.locator('[data-testid="manager-list"]').isVisible()) &&
          (await ctx.activeElementInfo(page)).testid === 'manager-preview',
        'M5：组合态事件后真实 Esc 在预览层返回列表并回焦「预览批量标记」',
        JSON.stringify(await ctx.activeElementInfo(page)),
      )
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('[data-testid="progress-manager"]'), null, {
        timeout: 8000,
      })
      await r4Sleep(160)
      ctx.check(
        (await ctx.activeElementInfo(page)).testid === 'progress-manager-open',
        'M5：列表层真实 Esc 关闭面板并回焦入口',
      )

      /* CharacterBrowser 弹层两层：isComposing / keyCode 229 的 Esc 不退出、不关闭；真实 Esc 正常回退 */
      await r4OpenCharacterBrowser(ctx, page, { searchName: '隆沃尔德' })
      await r4OpenAppearances(ctx, page, '隆沃尔德')
      await r4WaitAppearancesSettled(page)
      const charEv1 = await dispatchKey('[data-testid="appearance-back"]', { isComposing: true })
      await r4Sleep(250)
      ctx.check(
        (await page.locator('.appearance-panel').isVisible()) &&
          (await page.locator('.char-dialog').getAttribute('data-view')) === 'appearances' &&
          charEv1.isComposing === true,
        'M5：角色出场视图输入法组合态 Esc（isComposing=true）不退出、不关闭弹层',
        JSON.stringify(charEv1),
      )
      const charEv2 = await dispatchKey('[data-testid="appearance-back"]', {
        isComposing: false,
        keyCode: 229,
      })
      await r4Sleep(250)
      ctx.check(
        (await page.locator('.appearance-panel').isVisible()) &&
          (await page.locator('.char-dialog').getAttribute('data-view')) === 'appearances' &&
          charEv2.keyCode === 229,
        'M5：角色出场视图 keyCode 229 Esc（isComposing=false）不退出、不关闭弹层',
        JSON.stringify(charEv2),
      )
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('.appearance-panel'), null, { timeout: 8000 })
      await r4Sleep(170)
      const afterCharEsc = await page.evaluate(() => {
        const el = document.activeElement
        return {
          cls: String(el?.className || ''),
          row: el?.closest?.('.char-row')?.getAttribute('data-char-name') || '',
          testid: el?.getAttribute?.('data-testid') || '',
        }
      })
      ctx.check(
        (await page.locator('.char-dialog').getAttribute('data-view')) === 'characters' &&
          afterCharEsc.cls.includes('char-appear-btn') &&
          afterCharEsc.row === '隆沃尔德',
        'M5：组合态事件后真实 Esc 退出出场视图并回焦原「按任务」入口',
        JSON.stringify(afterCharEsc),
      )
      const charEv3 = await dispatchKey('[data-testid="character-search"]', {
        isComposing: false,
        keyCode: 229,
      })
      await r4Sleep(250)
      ctx.check(
        (await page.locator('.char-dialog').isVisible()) &&
          (await page.locator('.char-dialog').getAttribute('data-view')) === 'characters' &&
          charEv3.keyCode === 229,
        'M5：角色列表 keyCode 229 Esc（isComposing=false）不关闭弹层',
        JSON.stringify(charEv3),
      )
      const charEv4 = await dispatchKey('[data-testid="character-search"]', { isComposing: true })
      await r4Sleep(250)
      ctx.check(
        (await page.locator('.char-dialog').isVisible()) && charEv4.isComposing === true,
        'M5：角色列表输入法组合态 Esc（isComposing=true）不关闭弹层',
        JSON.stringify(charEv4),
      )
      await page.keyboard.press('Escape')
      await ctx.waitDialogClosed(page)
      await r4Sleep(160)
      ctx.check(
        (await ctx.activeElementInfo(page)).testid === 'character-entry',
        'M5：角色列表真实 Esc 关闭弹层并回焦角色入口',
        JSON.stringify(await ctx.activeElementInfo(page)),
      )
      ctx.assertClean(info, 'task61 组合态 Esc 与 229')
    } finally {
      await context.close()
    }
  }
}

async function runRound4ScopeUi(ctx, fixture) {
  console.log('\n  ── 四轮限定范围隔离：进度管理/角色出场（POST 限定、空集退出、错误重试、旧 release 拒绝、无泄漏） ──')
  const { release } = fixture
  const OLD_BUCKET = 'old-release-e2e'

  /* ---- S1：限定模式进度管理：只列已完成、无前置请求、批量撤销+本次撤销、无未完成泄漏 ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(true, {
        [release]: [R4_QUEST, R4_INCOMPLETE_QUEST],
        [OLD_BUCKET]: [65646],
      }),
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 2 个任务'),
        null,
        { timeout: 10000 },
      )
      await r4OpenManager(ctx, page)
      const dialog = page.locator('[data-testid="progress-manager"]')
      ctx.check(
        (await dialog.getAttribute('data-completed-only')) === 'true' &&
          (await dialog.getAttribute('data-release')) === release,
        'S1：限定模式面板 data-completed-only=true / data-release=当前 release',
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-scope"]').innerText()) ===
          '只看已完成 · 已完成 2 个任务' &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-result-count"]').innerText()) === '已完成任务 2 项',
        'S1：限定模式范围/结果计数只显示已完成任务数（不泄露全库总数）',
        JSON.stringify({
          scope: await page.locator('[data-testid="manager-scope"]').innerText(),
          count: await page.locator('[data-testid="manager-result-count"]').innerText(),
        }),
      )
      const limitedNote = ctx.normalizeWhitespace(await page.locator('[data-testid="manager-limited-note"]').innerText())
      ctx.check(
        limitedNote.includes('仅列出已完成任务') && limitedNote.includes('前置建议不会展示'),
        'S1：限定模式显示仅列已完成/不展示前置建议提示',
        limitedNote,
      )
      let rows = await r4ReadManagerRows(page)
      ctx.check(
        JSON.stringify(rows.map((row) => [row.questId, row.completed])) ===
          JSON.stringify([
            [R4_QUEST, true],
            [R4_INCOMPLETE_QUEST, true],
          ]),
        'S1：限定模式列表仅含当前 release 已完成 [65637,65638]（不含旧 release 桶 65646）',
        JSON.stringify(rows.map((row) => [row.questId, row.completed, row.name])),
      )
      const dialogText = ctx.normalizeWhitespace(await dialog.innerText())
      const hiddenNames = ['双剑于手', '破烂粉碎团', '英雄之卵', '如何加入双剑师行会', '悄然声息的双剑师']
      ctx.check(
        !dialogText.includes('双剑于手') &&
          !dialogText.includes('破烂粉碎团') &&
          !dialogText.includes('英雄之卵') &&
          dialogText.includes('如何加入双剑师行会') &&
          dialogText.includes('悄然声息的双剑师'),
        'S1：限定模式管理器不泄露任何未完成任务名（仅显示已完成任务）',
        hiddenNames.join(' / '),
      )
      ctx.check(
        r4Requests(ctx, info, '/story/prerequisites/' + release + '.json').length === 0 &&
          (await page.locator('[data-testid="manager-prereq-status"]').count()) === 0 &&
          (await page.locator('[data-testid="manager-preview"]').count()) === 0 &&
          (await page.locator('[data-testid="manager-preview-unmark"]').count()) === 1,
        'S1：限定模式不请求/不渲染前置数据与「预览批量标记」，仅保留批量撤销',
      )
      await ctx.shot(page, 'r4-manager-restricted')
      await r4SetManagerFilter(page, '65646')
      ctx.check(
        (await page.locator('[data-testid="manager-empty"]').count()) === 1 &&
          (await page.locator('[data-testid="manager-empty"]').innerText()).includes('没有匹配的已完成任务') &&
          (await page.locator('[data-testid="manager-task"]').count()) === 0,
        'S1：限定模式筛选未完成任务 ID 65646 → 无匹配空态（不泄露任务）',
      )
      await page.locator('[data-testid="manager-filter-clear"]').click()
      await r4Sleep(160)
      await page.locator('[data-testid="manager-select-all"]').click()
      await r4Sleep(120)
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 2 项',
        'S1：限定模式全选当前筛选=已选 2 项',
      )
      await r4OpenManagerPreview(ctx, page, 'unmark', { waitPrereq: false })
      ctx.check(
        (await page.locator('[data-testid="manager-preview"][data-operation]').getAttribute('data-operation')) === 'unmark' &&
          JSON.stringify(await r4PreviewTaskIds(page)) === JSON.stringify([R4_QUEST, R4_INCOMPLETE_QUEST]) &&
          (await page.locator('[data-testid="manager-prereq-options"]').count()) === 0,
        'S1：限定模式批量撤销预览仅列所选已完成 2 项，不出现前置区',
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) === '确认撤销 2 项',
        'S1：限定模式确认按钮为「确认撤销 2 项」',
      )
      await page.locator('[data-testid="manager-confirm"]').click()
      await r4WaitManagerResult(page, '已撤销 2 项任务的完成标记')
      let state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([]) &&
          JSON.stringify(state.oldIds) === JSON.stringify([65646]),
        'S1：批量撤销清空当前 release 完成集，旧 release 桶保持不变',
        JSON.stringify(state.stored.raw),
      )
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 0 个任务'),
        null,
        { timeout: 10000 },
      )
      ctx.check(
        (await page.locator('[data-testid="manager-empty"]').innerText()).includes('还没有已完成的任务') &&
          (await page.locator('[data-testid="directory-stats"]').innerText()).trim() === '只看已完成 · 0 章 · 0 个任务',
        'S1：撤销全部后管理器/Explore 进入空集指引（0 章 0 任务）',
        await page.locator('[data-testid="directory-stats"]').innerText(),
      )
      await page.locator('[data-testid="manager-undo-batch"]').click()
      await r4WaitManagerResult(page, '已撤销本次批量操作')
      state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([R4_QUEST, R4_INCOMPLETE_QUEST]) &&
          JSON.stringify(state.oldIds) === JSON.stringify([65646]),
        'S1：仅本次批量撤销在限定模式恢复 [65637,65638]',
        JSON.stringify(state.ids),
      )
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 2 个任务'),
        null,
        { timeout: 10000 },
      )
      rows = await r4ReadManagerRows(page)
      ctx.check(
        rows.length === 2 && rows.every((row) => row.completed),
        'S1：本次撤销后列表恢复 2 个已完成行',
        JSON.stringify(rows.map((row) => row.questId)),
      )
      /* 撤销单项 65638 → Explore 范围只剩 65637 */
      await r4SetManagerFilter(page, '65638')
      await r4SelectManagerTask(page, R4_INCOMPLETE_QUEST)
      await r4OpenManagerPreview(ctx, page, 'unmark', { waitPrereq: false })
      await page.locator('[data-testid="manager-confirm"]').click()
      await r4WaitManagerResult(page, '已撤销 1 项任务的完成标记')
      state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([R4_QUEST]),
        'S1：限定模式单项批量撤销只取消 65638',
        JSON.stringify(state.ids),
      )
      await r4CloseManager(ctx, page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      ctx.check(
        (await page.locator('[data-testid="directory-stats"]').innerText()).trim() === '只看已完成 · 1 章 · 1 个任务',
        'S1：关闭管理器后 Explore 范围按当前完成集 [65637] 更新',
        await page.locator('[data-testid="directory-stats"]').innerText(),
      )
      ctx.check(
        r4Requests(ctx, info, ctx.SEARCH_PATH).length === 0 &&
          r4Requests(ctx, info, ctx.CHARACTERS_PATH).length === 0 &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH).length === 0,
        'S1：限定模式管理器操作全程不触发 search/characters/appearances 请求（无 GET 回退）',
        JSON.stringify(info.requestLog.map((entry) => r4RequestPath(entry.url)).filter((p) => p.startsWith('/api/'))),
      )
      ctx.assertClean(info, 'task61 限定模式进度管理')
    } finally {
      await context.close()
    }
  }

  /* ---- S2a：限定模式出场列表：POST 限定、仅已完成、无泄漏、精确跳读 ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(true, { [release]: [R4_QUEST] }),
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      await r4OpenCharacterBrowser(ctx, page, { searchName: '隆沃尔德' })
      const appearBtn = page.locator('.char-row[data-char-name="隆沃尔德"] [data-testid="character-appearances"]')
      const appearanceRespPromise = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'POST',
        { timeout: 20000 },
      )
      await appearBtn.click()
      const appearanceResp = await appearanceRespPromise
      const appearanceBody = await appearanceResp.json().catch(() => null)
      await r4WaitAppearancesSettled(page)
      const appReq = appearanceResp.request()
      const appBody = r4PostBody({
        postData: appReq.postData(),
      })
      ctx.check(
        appReq.method() === 'POST' &&
          r4RequestQuery({ url: appReq.url() }).get('speaker') === '隆沃尔德' &&
          r4RequestQuery({ url: appReq.url() }).get('page') === '1' &&
          !r4RequestQuery({ url: appReq.url() }).has('chapter'),
        'S2a：限定出场列表使用同 URL POST 保留 speaker/page',
        appReq.url(),
      )
      ctx.check(
        JSON.stringify(appBody) === JSON.stringify({ release, questIds: [R4_QUEST] }),
        'S2a：限定出场 POST body={release,questIds:[65637]}',
        appReq.postData(),
      )
      ctx.check(
        appearanceResp.status() === 200 && appearanceBody?.total === 1 && appearanceBody.items.length === 1 && appearanceBody.items[0]?.questId === R4_QUEST,
        'S2a：限定出场接口仅返回 65637（total=1）',
        JSON.stringify(appearanceBody),
      )
      const panel = page.locator('.appearance-panel')
      ctx.check(
        (await panel.getAttribute('data-completed-only')) === 'true' &&
          (await panel.getAttribute('data-progress-scope-ready')) === 'true' &&
          (await panel.getAttribute('data-progress-release')) === release &&
          (await panel.getAttribute('data-manifest-release')) === release &&
          (await panel.getAttribute('data-release')) === release &&
          (await panel.getAttribute('data-speaker')) === '隆沃尔德' &&
          (await panel.getAttribute('data-total')) === '1',
        'S2a：限定出场面板 data-completed-only/scope-ready/release/speaker/total 正确',
      )
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('.appearance-scope').innerText()) ===
          '统计范围：全部章节 · 只看已完成' &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="appearance-total"]').innerText()) ===
            '只看已完成 · 共 1 个出场任务',
        'S2a：限定出场范围/总数标注只看已完成',
        JSON.stringify({
          scope: await page.locator('.appearance-scope').innerText(),
          total: await page.locator('[data-testid="appearance-total"]').innerText(),
        }),
      )
      const rows = await r4ReadAppearanceRows(page)
      ctx.check(
        rows.length === 1 && rows[0].order === 1 && rows[0].questId === R4_QUEST && rows[0].beat === 4 && rows[0].lines === '台词 20',
        'S2a：限定出场仅显示 65637（order1 / beat4 / 台词 20）',
        JSON.stringify(rows),
      )
      const panelText = ctx.normalizeWhitespace(await page.locator('.char-dialog').innerText())
      ctx.check(
        !panelText.includes('悄然声息的双剑师') &&
          !panelText.includes('黑市商人之死') &&
          !panelText.includes('辗转于商会间') &&
          !panelText.includes('65638'),
        'S2a：限定出场列表不泄露未完成出场任务名/ID',
        panelText.slice(0, 240),
      )
      ctx.check(
        r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET').length === 0 &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'POST').length === 1 &&
          r4Requests(ctx, info, `/story/prerequisites/${release}.json`).length === 0,
        'S2a：限定模式全程无出场 GET、无前置包请求（仅 1 次 POST）',
      )
      await ctx.shot(page, 'r4-appearances-restricted')
      await page.locator('.appearance-row-item[data-quest-id="65637"] [data-testid="appearance-item"]').click()
      await ctx.waitForReader(page, { questName: '如何加入双剑师行会' })
      await ctx.waitDialogClosed(page)
      await page.waitForFunction(
        (expected) => window.location.hash === expected,
        `#story/65637/4/${release}`,
        { timeout: 12000 },
      )
      await ctx.waitForLocator(page, ['已定位到指定行', '第 5 行'])
      ctx.check(
        (await page.locator('.sr-article .is-located, .sr-beat.is-located').count()) > 0 &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET').length === 0,
        'S2a：限定模式已完成任务出场跳读精确定位第 5 行（仍无 GET 回退）',
      )
      ctx.assertClean(info, 'task61 限定模式角色出场与跳读')
    } finally {
      await context.close()
    }
  }

  /* ---- S2b：限定模式出场空态（ids>0 无出场）→ 退出只看已完成自动 GET 回普通列表 ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(true, { [release]: [R4_QUEST] }),
    })
    let postCount = 0
    await context.route(`**${ctx.APPEARANCES_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'POST') {
        postCount += 1
        if (postCount === 1) {
          await r4FulfillJson(route, { release, version: fixture.version, total: 0, page: 1, items: [] })
          return
        }
      }
      await route.continue()
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenCharacterBrowser(ctx, page, { searchName: '隆沃尔德' })
      const appearBtn = page.locator('.char-row[data-char-name="隆沃尔德"] [data-testid="character-appearances"]')
      const postRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'POST',
        { timeout: 20000 },
      )
      await appearBtn.click()
      await postRespP
      await r4WaitAppearancesSettled(page)
      const empty = page.locator('[data-testid="appearance-empty"]')
      await empty.waitFor({ state: 'visible', timeout: 10000 })
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('.appearance-empty-title').innerText()) ===
          '已完成范围内没有可查看的出场任务' &&
          ctx.normalizeWhitespace(await page.locator('.appearance-empty-desc').innerText()).includes('在已完成的 1 个任务中'),
        'S2b：限定模式 ids>0 无出场 → 空态标题/说明正确',
        JSON.stringify({
          title: await page.locator('.appearance-empty-title').innerText(),
          desc: await page.locator('.appearance-empty-desc').innerText(),
        }),
      )
      ctx.check(
        (await page.locator('.appearance-row-item').count()) === 0 &&
          (await page.locator('[data-testid="appearance-progress-exit"]').count()) === 1 &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="appearance-total"]').innerText()) === '只看已完成 · 共 0 个出场任务',
        'S2b：空态无行、提供退出只看已完成、footer 显示只看已完成 · 共 0 个出场任务',
      )
      ctx.check(
        r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET').length === 0 &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'POST').length === 1,
        'S2b：退出前无 GET 回退（仅 1 次 POST 空响应）',
      )
      const getRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'GET' && r.status() === 200,
        { timeout: 20000 },
      )
      await page.locator('[data-testid="appearance-progress-exit"]').click()
      await getRespP
      await r4WaitAppearancesSettled(page)
      const rows = await r4ReadAppearanceRows(page)
      const panel = page.locator('.appearance-panel')
      ctx.check(
        rows.length === 4 &&
          (await panel.getAttribute('data-completed-only')) === 'false' &&
          (await panel.getAttribute('data-release')) === release &&
          ctx.normalizeWhitespace(await page.locator('.appearance-scope').innerText()) === '统计范围：全部章节' &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="appearance-total"]').innerText()) === '共 4 个出场任务',
        'S2b：出场视图内点退出只看已完成 → 切普通模式并自动 GET 重载 4 项',
        JSON.stringify({ rows: rows.length, scope: await page.locator('.appearance-scope').innerText() }),
      )
      ctx.check(
        (await page.locator('[data-testid="progress-toggle"]').getAttribute('aria-pressed')) === 'false' &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET').length === 1 &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'POST').length === 1,
        'S2b：退出后 Explore 开关同步关闭，请求记录 POST×1 + GET×1',
      )
      ctx.assertClean(info, 'task61 限定出场空态与退出')
    } finally {
      await context.close()
    }
  }

  /* ---- S2c：限定模式出场 503 错误 → 重试仍 POST（绝不 GET 回退） ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(true, { [release]: [R4_QUEST] }),
    })
    let postCount = 0
    await context.route(`**${ctx.APPEARANCES_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'POST') {
        postCount += 1
        if (postCount === 1) {
          await r4FulfillJson(route, { message: '出场服务暂不可用（e2e 503）', code: 'index_unavailable' }, 503)
          return
        }
      }
      await route.continue()
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenCharacterBrowser(ctx, page, { searchName: '隆沃尔德' })
      const appearBtn = page.locator('.char-row[data-char-name="隆沃尔德"] [data-testid="character-appearances"]')
      const errRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'POST' && r.status() === 503,
        { timeout: 20000 },
      )
      await appearBtn.click()
      await errRespP
      await r4WaitAppearancesSettled(page)
      const errorBox = page.locator('[data-testid="appearance-error"]')
      await errorBox.waitFor({ state: 'visible', timeout: 10000 })
      ctx.check(
        ctx.normalizeWhitespace(await errorBox.locator('.appearance-error-title').innerText()) === '出场任务暂时不可用' &&
          ctx.normalizeWhitespace(await errorBox.locator('.appearance-error-desc').innerText()).includes('出场服务暂不可用'),
        'S2c：限定出场 503 → 错误态「出场任务暂时不可用」并显示服务端说明',
        ctx.normalizeWhitespace(await errorBox.innerText()),
      )
      ctx.check(
        (await page.locator('[data-testid="appearance-retry"]').count()) === 1 &&
          (await page.locator('[data-testid="appearance-progress-reload"]').count()) === 0 &&
          (await page.locator('[data-testid="appearance-progress-exit"]').count()) === 0 &&
          (await page.locator('.appearance-row-item').count()) === 0,
        'S2c：503 为普通错误：仅提供重新载入，无行、无进度重载/退出按钮',
      )
      const retryRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'POST' && r.status() === 200,
        { timeout: 20000 },
      )
      await page.locator('[data-testid="appearance-retry"]').click()
      await retryRespP
      await r4WaitAppearancesSettled(page)
      const rows = await r4ReadAppearanceRows(page)
      const methods = r4Requests(ctx, info, ctx.APPEARANCES_PATH).map((entry) => entry.method)
      ctx.check(
        rows.length === 1 &&
          rows[0].questId === R4_QUEST &&
          JSON.stringify(methods) === JSON.stringify(['POST', 'POST']) &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET').length === 0,
        'S2c：重试仍使用 POST 并成功加载 1 项（无 GET 回退）',
        JSON.stringify({ rows: rows.map((row) => row.questId), methods }),
      )
      ctx.assertClean(info, 'task61 限定出场 503 重试', [/Failed to load resource: the server responded with a status of 503/i])
    } finally {
      await context.close()
    }
  }

  /* ---- S2d：限定模式响应旧 release → 响应层拒绝（已完成范围无效、无行、无自动重载、不误标）；非法 release → invalid payload；退出/恢复后可跳读 ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(true, { [release]: [R4_QUEST] }),
    })
    const oldItem = {
      questId: R4_QUEST,
      questName: '如何加入双剑师行会',
      chapterId: 69,
      chapterTitle: '双剑师任务',
      lines: 20,
      beat: 4,
    }
    let appRequests = 0
    await context.route(`**${ctx.APPEARANCES_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'POST') {
        appRequests += 1
        await r4FulfillJson(route, {
          release: 'old-release-e2e',
          version: 'old-version-e2e',
          total: 1,
          page: 1,
          items: [oldItem],
        })
        return
      }
      await route.continue()
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenCharacterBrowser(ctx, page, { searchName: '隆沃尔德' })
      const catalogBefore = r4Requests(ctx, info, `/story/${release}/catalog.json`).length
      const manifestBefore = r4Requests(ctx, info, '/story/manifest.json').length
      const hashBefore = ctx.currentHash(page)
      const appearBtn = page.locator('.char-row[data-char-name="隆沃尔德"] [data-testid="character-appearances"]')
      const oldRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'POST',
        { timeout: 20000 },
      )
      await appearBtn.click()
      const oldResp = await oldRespP
      await r4WaitAppearancesSettled(page)
      const errorBox = page.locator('[data-testid="appearance-error"]')
      await errorBox.waitFor({ state: 'visible', timeout: 10000 })
      const errTitle = ctx.normalizeWhitespace(await page.locator('.appearance-error-title').innerText())
      const errDesc = ctx.normalizeWhitespace(await page.locator('.appearance-error-desc').innerText())
      ctx.check(
        errTitle === '已完成范围无效' && errDesc.includes('出场任务版本与当前剧情目录不一致'),
        'S2d：限定模式响应旧 release → 响应层拒绝「已完成范围无效 / 版本不一致」',
        JSON.stringify({ errTitle, errDesc }),
      )
      ctx.check(
        (await page.locator('.appearance-row-item').count()) === 0 &&
          (await page.locator('[data-testid="appearance-item"]').count()) === 0 &&
          (await page.locator('.appearance-panel').getAttribute('data-total')) === '0' &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="appearance-total"]').innerText()) === '出场任务未载入',
        'S2d：旧 release 响应不渲染任何行（data-total=0 / footer 出场任务未载入）',
      )
      ctx.check(
        (await page.locator('[data-testid="appearance-progress-reload"]').count()) === 1 &&
          (await page.locator('[data-testid="appearance-progress-exit"]').count()) === 1 &&
          (await page.locator('[data-testid="appearance-retry"]').count()) === 0,
        'S2d：旧 release 进度错误提供重新载入目录/退出只看已完成（无普通重试）',
      )
      await r4Sleep(400)
      const oldBody = r4PostBody({ postData: oldResp.request().postData() })
      ctx.check(
        appRequests === 1 &&
          JSON.stringify(oldBody) === JSON.stringify({ release, questIds: [R4_QUEST] }) &&
          r4Requests(ctx, info, `/story/${release}/catalog.json`).length === catalogBefore &&
          r4Requests(ctx, info, '/story/manifest.json').length === manifestBefore &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET').length === 0,
        'S2d：旧 release 响应仅 1 次 POST 且无 GET 回退/无自动目录重载',
        JSON.stringify({ appRequests, oldBody }),
      )
      ctx.check(
        ctx.currentHash(page) === hashBefore &&
          (await page.locator('.sr-root').count()) === 0 &&
          (await page.locator('.appearance-panel').isVisible()) &&
          (await page.locator('.char-dialog').isVisible()),
        'S2d：旧 release 响应不导航/不挂载阅读器/不关闭弹层（不误标）',
      )
      const getRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'GET' && r.status() === 200,
        { timeout: 20000 },
      )
      await page.locator('[data-testid="appearance-progress-exit"]').click()
      await getRespP
      await r4WaitAppearancesSettled(page)
      const rows = await r4ReadAppearanceRows(page)
      ctx.check(
        rows.length === 4 &&
          (await page.locator('.appearance-panel').getAttribute('data-completed-only')) === 'false' &&
          (await page.locator('.appearance-panel').getAttribute('data-release')) === release &&
          (await page.locator('[data-testid="progress-toggle"]').getAttribute('aria-pressed')) === 'false',
        'S2d：旧 release 错误内点退出只看已完成 → 普通模式自动 GET 重载 4 项',
        JSON.stringify({ rows: rows.length }),
      )
      ctx.assertClean(info, 'task61 限定出场旧 release 拒绝')
    } finally {
      await context.close()
    }
  }
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(true, { [release]: [R4_QUEST] }),
    })
    const item = {
      questId: R4_QUEST,
      questName: '如何加入双剑师行会',
      chapterId: 69,
      chapterTitle: '双剑师任务',
      lines: 20,
      beat: 4,
    }
    let mode = 'invalid'
    let appRequests = 0
    await context.route(`**${ctx.APPEARANCES_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'POST') {
        appRequests += 1
        if (mode === 'invalid') {
          await r4FulfillJson(route, { release: 'bad release!', version: fixture.version, total: 1, page: 1, items: [item] })
          return
        }
      }
      await route.continue()
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenCharacterBrowser(ctx, page, { searchName: '隆沃尔德' })
      const catalogBefore = r4Requests(ctx, info, `/story/${release}/catalog.json`).length
      const manifestBefore = r4Requests(ctx, info, '/story/manifest.json').length
      const hashBefore = ctx.currentHash(page)
      const appearBtn = page.locator('.char-row[data-char-name="隆沃尔德"] [data-testid="character-appearances"]')
      const invalidRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'POST',
        { timeout: 20000 },
      )
      await appearBtn.click()
      await invalidRespP
      await r4WaitAppearancesSettled(page)
      await page.locator('[data-testid="appearance-error"]').waitFor({ state: 'visible', timeout: 10000 })
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('.appearance-error-title').innerText()) === '出场任务加载失败' &&
          ctx.normalizeWhitespace(await page.locator('.appearance-error-desc').innerText()).includes('invalid payload'),
        'S2d：限定模式响应非法 release → 普通 invalid payload 错误态（出场任务加载失败）',
      )
      ctx.check(
        (await page.locator('.appearance-row-item').count()) === 0 &&
          (await page.locator('.appearance-panel').getAttribute('data-total')) === '0' &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="appearance-total"]').innerText()) === '出场任务未载入' &&
          (await page.locator('[data-testid="appearance-retry"]').count()) === 1 &&
          (await page.locator('[data-testid="appearance-progress-reload"]').count()) === 0 &&
          (await page.locator('[data-testid="appearance-progress-exit"]').count()) === 0,
        'S2d：非法 release 响应无行/无进度按钮，仅普通重新载入（不误跳读）',
      )
      await r4Sleep(320)
      ctx.check(
        appRequests === 1 &&
          r4Requests(ctx, info, `/story/${release}/catalog.json`).length === catalogBefore &&
          r4Requests(ctx, info, '/story/manifest.json').length === manifestBefore &&
          ctx.currentHash(page) === hashBefore &&
          (await page.locator('.sr-root').count()) === 0,
        'S2d：非法 release 响应仅 1 次 POST，无自动重试/目录重载/导航',
      )
      mode = 'valid'
      const okRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'POST' && r.status() === 200,
        { timeout: 20000 },
      )
      await page.locator('[data-testid="appearance-retry"]').click()
      await okRespP
      await r4WaitAppearancesSettled(page)
      const rows = await r4ReadAppearanceRows(page)
      ctx.check(
        appRequests === 2 &&
          rows.length === 1 &&
          rows[0].questId === R4_QUEST &&
          (await page.locator('.appearance-panel').getAttribute('data-release')) === release &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET').length === 0,
        'S2d：恢复合法 POST 响应后重试成功显示 1 项（仍仅 POST）',
        JSON.stringify({ appRequests, rows: rows.map((row) => row.questId) }),
      )
      await page.locator('.appearance-row-item[data-quest-id="65637"] [data-testid="appearance-item"]').click()
      await ctx.waitForReader(page, { questName: '如何加入双剑师行会' })
      await ctx.waitDialogClosed(page)
      await page.waitForFunction(
        (expected) => window.location.hash === expected,
        `#story/65637/4/${release}`,
        { timeout: 12000 },
      )
      await ctx.waitForLocator(page, ['已定位到指定行', '第 5 行'])
      ctx.check(
        (await page.locator('.sr-article .is-located, .sr-beat.is-located').count()) > 0 &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET').length === 0,
        'S2d：恢复同版本响应后出场跳读精确定位第 5 行（无 GET 回退）',
      )
      ctx.assertClean(info, 'task61 限定出场非法 release')
    } finally {
      await context.close()
    }
  }

  /* ---- S3：Reader 直达边界：无 beat 仅打开任务；beat 无 release 不误定位（来源版本缺失防御） ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await page.goto(`${ctx.baseUrl}#story/${R4_INCOMPLETE_QUEST}`, { waitUntil: 'load' })
      await ctx.waitForReader(page, { questName: '悄然声息的双剑师' })
      await r4Sleep(450)
      ctx.check(
        ctx.currentHash(page) === `#story/${R4_INCOMPLETE_QUEST}` &&
          (await page.locator('.sr-article .is-located, .sr-beat.is-located').count()) === 0 &&
          (await page.locator('.sr-locator.is-release-mismatch').count()) === 0,
        'S3：直达 #story/<qid>（无 beat）仅打开任务，不误标任何行',
        ctx.currentHash(page),
      )
      await page.goto(`${ctx.baseUrl}#story/${R4_INCOMPLETE_QUEST}/3`, { waitUntil: 'load' })
      await ctx.waitForReader(page, { questName: '悄然声息的双剑师' })
      await page.waitForFunction(
        () => (document.querySelector('.sr-locator')?.textContent || '').includes('无法准确定位指定行'),
        null,
        { timeout: 12000 },
      )
      const title = ctx.normalizeWhitespace(await page.locator('.sr-locator-title').innerText())
      const note = ctx.normalizeWhitespace(await page.locator('.sr-locator-note').innerText())
      ctx.check(
        title === '无法准确定位指定行' &&
          note.includes('缺少版本标识') &&
          (await page.locator('.sr-article .is-located, .sr-beat.is-located').count()) === 0 &&
          ctx.currentHash(page) === `#story/${R4_INCOMPLETE_QUEST}/3`,
        'S3：beat 链接缺 release → 提示缺少版本标识且不高亮/不误定位',
        JSON.stringify({ title, note, hash: ctx.currentHash(page) }),
      )
      ctx.assertClean(info, 'task61 Reader 缺 beat/缺 release 边界')
    } finally {
      await context.close()
    }
  }

  /* ---- S4：限定搜索 200 旧 release / 同版越界 questId → 整包拒绝、无旧命中、不 GET；普通旧 release 仍展示 ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(true, { [release]: [R4_QUEST], [OLD_BUCKET]: [65646] }),
    })
    const oldEnvelope = {
      release: 'old-release-e2e',
      version: 'old-version-e2e',
      total: 1,
      page: 1,
      items: [
        {
          questId: R4_QUEST,
          questName: '旧版本任务',
          chapterId: 69,
          chapterTitle: '旧章节',
          beat: 0,
          kind: 3,
          speaker: '旧角色',
          text: '旧版本台词',
          path: 'quest/001/ClsRog001_00101',
        },
      ],
    }
    let searchPostCount = 0
    await context.route(`**${ctx.SEARCH_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'POST') {
        searchPostCount += 1
        await r4FulfillJson(route, oldEnvelope)
        return
      }
      await route.continue()
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      const manifestBefore = r4Requests(ctx, info, '/story/manifest.json').length
      const catalogBefore = r4Requests(ctx, info, `/story/${release}/catalog.json`).length
      const postRespP = page.waitForResponse(
        (r) => r4RequestPath(r.url()) === ctx.SEARCH_PATH && r.request().method() === 'POST',
        { timeout: 20000 },
      )
      await page.locator('#ex-q').fill('水晶')
      await page.locator('#ex-q').press('Enter')
      const postResp = await postRespP
      await page.locator('[data-testid="results-progress-error"]').waitFor({ state: 'visible', timeout: 10000 })
      await r4Sleep(150)
      const errorEl = page.locator('[data-testid="results-progress-error"]')
      const scopeTag = ctx.normalizeWhitespace(await page.locator('[data-testid="results-scope-tag"]').innerText())
      const summary = ctx.normalizeWhitespace(await page.locator('[data-testid="results-summary"]').innerText())
      ctx.check(
        postResp.status() === 200 &&
          (await errorEl.getAttribute('class')).includes('ex-progress-error') &&
          ctx.normalizeWhitespace(await errorEl.locator('.ex-state-title').innerText()) === '已完成范围无效' &&
          ctx.normalizeWhitespace(await errorEl.locator('.ex-state-desc').innerText()) ===
            '检索结果版本与当前剧情目录不一致；请重新载入目录后再试，或退出只看已完成。',
        'S4：限定搜索 200 旧 release → 进度错误「已完成范围无效 / 版本不一致」',
        JSON.stringify({
          title: await errorEl.locator('.ex-state-title').innerText(),
          desc: await errorEl.locator('.ex-state-desc').innerText(),
        }),
      )
      ctx.check(
        scopeTag === '只看已完成' &&
          summary.includes('检索未完成') &&
          (await page.locator('.ex-hit').count()) === 0 &&
          (await page.locator('[data-testid="results-progress-reload"]').count()) === 1 &&
          (await page.locator('[data-testid="results-progress-exit"]').count()) === 1 &&
          (await page.locator('[data-testid="search-retry"]').count()) === 0,
        'S4：限定搜索旧 release 无命中、summary 保留只看已完成/检索未完成、仅进度重载/退出（无普通重新检索）',
        JSON.stringify({ scopeTag, summary, hits: await page.locator('.ex-hit').count() }),
      )
      ctx.check(
        (await page.locator('.ex-results').getAttribute('data-release')) === '' &&
          !(await page.locator('.ex-results').innerText()).includes('旧版本任务') &&
          !(await page.locator('.ex-results').innerText()).includes('旧版本台词') &&
          !(await page.locator('.ex-results').innerText()).includes('旧角色'),
        'S4：限定搜索旧 release 整包拒绝：data-release 为空且结果区无任何旧任务/角色/台词',
        JSON.stringify({ release: await page.locator('.ex-results').getAttribute('data-release') }),
      )
      const posts = r4Requests(ctx, info, ctx.SEARCH_PATH, 'POST')
      const body = r4PostBody(posts[0])
      ctx.check(
        posts.length === 1 &&
          searchPostCount === 1 &&
          r4Requests(ctx, info, ctx.SEARCH_PATH, 'GET').length === 0 &&
          r4RequestQuery(posts[0]).get('q') === '水晶' &&
          r4RequestQuery(posts[0]).get('page') === '1' &&
          JSON.stringify(body) === JSON.stringify({ release, questIds: [R4_QUEST] }),
        'S4：限定搜索旧 release 仅 1 次 POST（保留 q/page，body={release,questIds:[65637]}）、0 GET',
        JSON.stringify({ methods: r4Requests(ctx, info, ctx.SEARCH_PATH).map((e) => e.method), body }),
      )
      await r4Sleep(350)
      ctx.check(
        searchPostCount === 1 &&
          r4Requests(ctx, info, ctx.SEARCH_PATH, 'GET').length === 0 &&
          r4Requests(ctx, info, '/story/manifest.json').length === manifestBefore &&
          r4Requests(ctx, info, `/story/${release}/catalog.json`).length === catalogBefore &&
          (await page.locator('[data-testid="results-progress-error"]').isVisible()),
        'S4：限定搜索旧 release 不自动重试、不触发目录重载（manifest/catalog 计数不变）',
        JSON.stringify({
          manifest: [manifestBefore, r4Requests(ctx, info, '/story/manifest.json').length],
          catalog: [catalogBefore, r4Requests(ctx, info, `/story/${release}/catalog.json`).length],
        }),
      )
      const exitGetP = page.waitForResponse(
        (r) =>
          r4RequestPath(r.url()) === ctx.SEARCH_PATH && r.request().method() === 'GET' && r.status() === 200,
        { timeout: 20000 },
      )
      await page.locator('[data-testid="results-progress-exit"]').click()
      await exitGetP
      await page.waitForFunction(() => document.querySelectorAll('.ex-hit').length > 0, null, { timeout: 15000 })
      await r4Sleep(150)
      const state = await r4StoredIds(ctx, page, release)
      ctx.check(
        (await page.locator('[data-testid="progress-toggle"]').getAttribute('aria-pressed')) === 'false' &&
          (await page.locator('[data-testid="results-progress-error"]').count()) === 0 &&
          (await page.locator('.ex-results').getAttribute('data-release')) === release &&
          (await page.locator('.ex-hit').count()) > 0 &&
          r4Requests(ctx, info, ctx.SEARCH_PATH, 'POST').length === 1 &&
          r4Requests(ctx, info, ctx.SEARCH_PATH, 'GET').length === 1,
        'S4：旧 release 错误内点退出只看已完成 → 自动 1 次普通 GET 重查成功（POST×1 + GET×1）',
        JSON.stringify({ methods: r4Requests(ctx, info, ctx.SEARCH_PATH).map((e) => e.method) }),
      )
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([R4_QUEST]) &&
          JSON.stringify(state.oldIds) === JSON.stringify([65646]),
        'S4：搜索退出模式不改本机完成记录（当前 [65637]、旧 release 桶 [65646] 保留）',
        JSON.stringify(state.stored.raw),
      )
      ctx.assertClean(info, 'task61 限定搜索旧 release')
    } finally {
      await context.close()
    }
  }
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(true, { [release]: [R4_QUEST] }),
    })
    const mixedEnvelope = {
      release,
      version: fixture.version,
      total: 2,
      page: 1,
      items: [
        {
          questId: R4_QUEST,
          questName: '允许项任务',
          chapterId: 69,
          chapterTitle: '双剑师任务',
          beat: 0,
          kind: 3,
          speaker: '允许角色',
          text: '允许项台词',
          path: 'quest/001/ClsRog001_00101',
        },
        {
          questId: R4_INCOMPLETE_QUEST,
          questName: '越界项任务',
          chapterId: 69,
          chapterTitle: '双剑师任务',
          beat: 0,
          kind: 3,
          speaker: '越界角色',
          text: '越界项台词',
          path: 'quest/001/ClsRog001_00102',
        },
      ],
    }
    let postCount = 0
    await context.route(`**${ctx.SEARCH_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'POST') {
        postCount += 1
        await r4FulfillJson(route, mixedEnvelope)
        return
      }
      await route.continue()
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      const manifestBefore = r4Requests(ctx, info, '/story/manifest.json').length
      const catalogBefore = r4Requests(ctx, info, `/story/${release}/catalog.json`).length
      const postRespP = page.waitForResponse(
        (r) => r4RequestPath(r.url()) === ctx.SEARCH_PATH && r.request().method() === 'POST' && r.status() === 200,
        { timeout: 20000 },
      )
      await page.locator('#ex-q').fill('越界')
      await page.locator('#ex-q').press('Enter')
      await postRespP
      await page.locator('[data-testid="results-progress-error"]').waitFor({ state: 'visible', timeout: 10000 })
      await r4Sleep(150)
      const errorEl = page.locator('[data-testid="results-progress-error"]')
      ctx.check(
        ctx.normalizeWhitespace(await errorEl.locator('.ex-state-title').innerText()) === '已完成范围无效' &&
          ctx.normalizeWhitespace(await errorEl.locator('.ex-state-desc').innerText()) ===
            '检索结果包含当前已完成范围之外的任务；请重新载入目录后再试，或退出只看已完成。',
        'S4：限定搜索同版越界 questId（混合合法+越界）→ 整包拒绝「已完成范围无效 / 超出已完成范围」',
        JSON.stringify({
          title: await errorEl.locator('.ex-state-title').innerText(),
          desc: await errorEl.locator('.ex-state-desc').innerText(),
        }),
      )
      const resultsText = await page.locator('.ex-results').innerText()
      ctx.check(
        (await page.locator('.ex-hit').count()) === 0 &&
          !resultsText.includes('允许项任务') &&
          !resultsText.includes('允许项台词') &&
          !resultsText.includes('越界项任务') &&
          !resultsText.includes('越界项台词') &&
          (await page.locator('.ex-results').getAttribute('data-release')) === '' &&
          (await page.locator('[data-testid="results-progress-reload"]').count()) === 1 &&
          (await page.locator('[data-testid="results-progress-exit"]').count()) === 1 &&
          (await page.locator('[data-testid="search-retry"]').count()) === 0,
        'S4：同版越界 questId 整包拒绝：合法与越界项均不展示、0 命中、无普通 retry',
        JSON.stringify({ hits: await page.locator('.ex-hit').count(), release: await page.locator('.ex-results').getAttribute('data-release') }),
      )
      ctx.check(
        postCount === 1 &&
          r4Requests(ctx, info, ctx.SEARCH_PATH, 'POST').length === 1 &&
          r4Requests(ctx, info, ctx.SEARCH_PATH, 'GET').length === 0 &&
          r4Requests(ctx, info, '/story/manifest.json').length === manifestBefore &&
          r4Requests(ctx, info, `/story/${release}/catalog.json`).length === catalogBefore,
        'S4：同版越界 questId 仅 1 次 POST、0 GET、无自动目录重载',
        JSON.stringify({ postCount, methods: r4Requests(ctx, info, ctx.SEARCH_PATH).map((e) => e.method) }),
      )
      await r4Sleep(300)
      ctx.check(
        postCount === 1 && r4Requests(ctx, info, ctx.SEARCH_PATH, 'GET').length === 0,
        'S4：同版越界 questId 不自动重试（300ms 后仍只有 1 次 POST）',
      )
      /* 点「重新载入目录」：仍以限定 POST 重查，绝无 GET 回退 */
      const reloadP = page.waitForResponse(
        (r) => r4RequestPath(r.url()) === ctx.SEARCH_PATH && r.request().method() === 'POST',
        { timeout: 25000 },
      )
      await page.locator('[data-testid="results-progress-reload"]').click()
      await reloadP
      await r4Sleep(300)
      ctx.check(
        postCount === 2 &&
          r4Requests(ctx, info, ctx.SEARCH_PATH, 'POST').length === 2 &&
          r4Requests(ctx, info, ctx.SEARCH_PATH, 'GET').length === 0 &&
          (await page.locator('[data-testid="results-progress-error"]').isVisible()) &&
          (await page.locator('.ex-hit').count()) === 0,
        'S4：同版越界错误内点重新载入目录 → 仍 POST 重查（第 2 次 POST、0 GET），不展示越界项',
        JSON.stringify({ postCount, methods: r4Requests(ctx, info, ctx.SEARCH_PATH).map((e) => e.method) }),
      )
      ctx.assertClean(info, 'task61 限定搜索越界 questId')
    } finally {
      await context.close()
    }
  }
  {
    /* 普通模式完全不变：200 旧 release 搜索照常展示 */
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await context.route(`**${ctx.SEARCH_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'GET') {
        await r4FulfillJson(route, {
          release: 'old-release-e2e',
          version: 'old-version-e2e',
          total: 1,
          page: 1,
          items: [
            {
              questId: R4_QUEST,
              questName: '旧版本任务',
              chapterId: 69,
              chapterTitle: '旧章节',
              beat: 0,
              kind: 3,
              speaker: '旧角色',
              text: '旧版本台词',
              path: 'quest/001/ClsRog001_00101',
            },
          ],
        })
        return
      }
      await route.continue()
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      const getP = page.waitForResponse(
        (r) => r4RequestPath(r.url()) === ctx.SEARCH_PATH && r.request().method() === 'GET' && r.status() === 200,
        { timeout: 20000 },
      )
      await page.locator('#ex-q').fill('水晶')
      await page.locator('#ex-q').press('Enter')
      await getP
      await page.waitForFunction(() => document.querySelectorAll('.ex-hit').length === 1, null, { timeout: 10000 })
      await r4Sleep(120)
      const hitText = await page.locator('.ex-hit').innerText()
      ctx.check(
        hitText.includes('旧版本任务') &&
          hitText.includes('旧版本台词') &&
          (await page.locator('.ex-results').getAttribute('data-release')) === 'old-release-e2e' &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="results-summary"]').innerText()).includes('数据版本 old-version-e2e') &&
          (await page.locator('[data-testid="results-progress-error"]').count()) === 0 &&
          (await page.locator('[data-testid="results-scope-tag"]').count()) === 0,
        'S4：普通模式 200 旧 release 搜索照常展示（无进度错误/无范围标签，data-release=old）',
        JSON.stringify({ release: await page.locator('.ex-results').getAttribute('data-release'), summary: await page.locator('[data-testid="results-summary"]').innerText() }),
      )
      ctx.check(
        r4Requests(ctx, info, ctx.SEARCH_PATH, 'GET').length === 1 &&
          r4Requests(ctx, info, ctx.SEARCH_PATH, 'POST').length === 0,
        'S4：普通模式搜索仅 1 次 GET、无 POST',
      )
      ctx.assertClean(info, 'task61 普通模式旧 release 搜索')
    } finally {
      await context.close()
    }
  }

  /* ---- S5：限定角色 200 旧 release → 进度错误、无旧行、无关注污染、不 GET；items=[] 旧版仍报错；退出恢复普通 GET ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    const favoriteRaw = JSON.stringify({
      version: 1,
      favorites: [
        {
          name: '阿尔菲诺',
          lines: 6643,
          quests: 533,
          release,
          version: fixture.version,
          savedAt: 1,
        },
        { name: '隆沃尔德', pendingSync: true },
      ],
    })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(true, { [release]: [R4_QUEST] }),
      'ffxiv.characters.v1': favoriteRaw,
    })
    let charPostCount = 0
    await context.route(`**${ctx.CHARACTERS_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'POST') {
        charPostCount += 1
        await r4FulfillJson(route, {
          release: 'old-release-e2e',
          version: 'old-version-e2e',
          total: 1,
          page: 1,
          items: [{ name: '旧版本角色', lines: 99, quests: 1 }],
        })
        return
      }
      await route.continue()
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      const beforeRaw = await page.evaluate(() => localStorage.getItem('ffxiv.characters.v1'))
      const manifestBefore = r4Requests(ctx, info, '/story/manifest.json').length
      const catalogBefore = r4Requests(ctx, info, `/story/${release}/catalog.json`).length
      const postRespP = page.waitForResponse(
        (r) => r4RequestPath(r.url()) === ctx.CHARACTERS_PATH && r.request().method() === 'POST',
        { timeout: 20000 },
      )
      await page.locator('.ex-char-entry[data-testid="character-entry"]').click()
      await postRespP
      await page.locator('[data-testid="character-error"]').waitFor({ state: 'visible', timeout: 10000 })
      await r4Sleep(150)
      const dialog = page.locator('.char-dialog')
      const errorEl = page.locator('[data-testid="character-error"]')
      ctx.check(
        (await errorEl.getAttribute('class')).includes('char-error') &&
          (await errorEl.getAttribute('role')) === 'alert' &&
          ctx.normalizeWhitespace(await errorEl.locator('.char-error-title').innerText()) === '已完成范围无效' &&
          ctx.normalizeWhitespace(await errorEl.locator('.char-error-desc').innerText()) ===
            '角色统计版本与当前剧情目录不一致；请重新载入目录后再试，或退出只看已完成。',
        'S5：限定角色 200 旧 release → 进度错误「已完成范围无效 / 角色统计版本不一致」',
        JSON.stringify({
          title: await errorEl.locator('.char-error-title').innerText(),
          desc: await errorEl.locator('.char-error-desc').innerText(),
        }),
      )
      ctx.check(
        (await page.locator('.char-row').count()) === 0 &&
          (await page.locator('.char-fav-row').count()) === 0 &&
          ctx.normalizeWhitespace(await page.locator('.char-total').innerText()) === '角色档案未载入' &&
          !(await dialog.innerText()).includes('旧版本角色') &&
          !(await dialog.innerText()).includes('台词 99'),
        'S5：旧 release 角色响应不渲染任何行/关注行与旧统计，footer 显示角色档案未载入',
        JSON.stringify({ rows: await page.locator('.char-row').count(), favRows: await page.locator('.char-fav-row').count(), total: await page.locator('.char-total').innerText() }),
      )
      ctx.check(
        (await page.locator('[data-testid="char-progress-reload"]').count()) === 1 &&
          (await page.locator('[data-testid="char-progress-exit"]').count()) === 1 &&
          (await page.locator('[data-testid="character-retry"]').count()) === 0 &&
          (await page.locator('.char-retry').count()) === 0,
        'S5：限定角色进度错误仅提供重新载入目录/退出只看已完成，无普通重试',
      )
      ctx.check(
        (await dialog.getAttribute('data-completed-only')) === 'true' &&
          (await dialog.getAttribute('data-progress-release')) === release &&
          (await dialog.getAttribute('data-manifest-release')) === release &&
          (await dialog.getAttribute('data-progress-scope-ready')) === 'true',
        'S5：角色弹层进度属性仍绑定当前 release 且 scope-ready=true',
        JSON.stringify({
          progress: await dialog.getAttribute('data-progress-release'),
          manifest: await dialog.getAttribute('data-manifest-release'),
          scope: await dialog.getAttribute('data-progress-scope-ready'),
        }),
      )
      const charsPosts = r4Requests(ctx, info, ctx.CHARACTERS_PATH, 'POST')
      const body = r4PostBody(charsPosts[0])
      const afterRaw = await page.evaluate(() => localStorage.getItem('ffxiv.characters.v1'))
      ctx.check(
        charsPosts.length === 1 &&
          charPostCount === 1 &&
          r4Requests(ctx, info, ctx.CHARACTERS_PATH, 'GET').length === 0 &&
          r4RequestQuery(charsPosts[0]).get('page') === '1' &&
          JSON.stringify(body) === JSON.stringify({ release, questIds: [R4_QUEST] }),
        'S5：限定角色仅 1 次 POST（body={release,questIds:[65637]}）、0 GET、无旧响应回退',
        JSON.stringify({ methods: r4Requests(ctx, info, ctx.CHARACTERS_PATH).map((e) => e.method), body }),
      )
      ctx.check(
        beforeRaw === favoriteRaw && afterRaw === beforeRaw,
        'S5：旧 release 角色响应不污染关注存储（ffxiv.characters.v1 前后逐字节一致，pending 仍 pending）',
        JSON.stringify({ before: beforeRaw, after: afterRaw }),
      )
      await r4Sleep(350)
      ctx.check(
        charPostCount === 1 &&
          r4Requests(ctx, info, ctx.CHARACTERS_PATH, 'GET').length === 0 &&
          r4Requests(ctx, info, '/story/manifest.json').length === manifestBefore &&
          r4Requests(ctx, info, `/story/${release}/catalog.json`).length === catalogBefore &&
          (await page.locator('[data-testid="character-error"]').isVisible()),
        'S5：限定角色旧 release 不自动重试、不触发目录重载（manifest/catalog 计数不变）',
        JSON.stringify({ manifest: [manifestBefore, r4Requests(ctx, info, '/story/manifest.json').length], catalog: [catalogBefore, r4Requests(ctx, info, `/story/${release}/catalog.json`).length] }),
      )
      /* 退出只看已完成 → 自动普通 GET 重查 20 行角色 */
      const exitGetP = page.waitForResponse(
        (r) => r4RequestPath(r.url()) === ctx.CHARACTERS_PATH && r.request().method() === 'GET' && r.status() === 200,
        { timeout: 20000 },
      )
      await page.locator('[data-testid="char-progress-exit"]').click()
      await exitGetP
      await page.waitForFunction(() => document.querySelectorAll('.char-row').length > 0, null, { timeout: 12000 })
      await r4Sleep(150)
      ctx.check(
        (await page.locator('[data-testid="character-error"]').count()) === 0 &&
          (await dialog.getAttribute('data-completed-only')) === 'false' &&
          (await page.locator('.char-row').count()) > 0 &&
          !(await page.locator('.char-total').innerText()).includes('角色档案未载入') &&
          r4Requests(ctx, info, ctx.CHARACTERS_PATH, 'POST').length === 1 &&
          r4Requests(ctx, info, ctx.CHARACTERS_PATH, 'GET').length === 1,
        'S5：角色旧 release 错误内退出只看已完成 → 自动普通 GET 重查成功（POST×1 + GET×1）',
        JSON.stringify({ methods: r4Requests(ctx, info, ctx.CHARACTERS_PATH).map((e) => e.method), rows: await page.locator('.char-row').count() }),
      )
      ctx.assertClean(info, 'task61 限定角色旧 release')
    } finally {
      await context.close()
    }
  }
  {
    /* 旧 release + items:[] 仍必须报进度错误，不能显示空态 */
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(true, { [release]: [R4_QUEST] }),
    })
    await context.route(`**${ctx.CHARACTERS_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'POST') {
        await r4FulfillJson(route, { release: 'old-release-e2e', version: 'old-version-e2e', total: 0, page: 1, items: [] })
        return
      }
      await route.continue()
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      await page.locator('.ex-char-entry[data-testid="character-entry"]').click()
      await page.locator('[data-testid="character-error"]').waitFor({ state: 'visible', timeout: 10000 })
      await r4Sleep(150)
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('.char-error-title').innerText()) === '已完成范围无效' &&
          ctx.normalizeWhitespace(await page.locator('.char-error-desc').innerText()) ===
            '角色统计版本与当前剧情目录不一致；请重新载入目录后再试，或退出只看已完成。' &&
          (await page.locator('[data-testid="character-empty"]').count()) === 0 &&
          (await page.locator('.char-row').count()) === 0 &&
          r4Requests(ctx, info, ctx.CHARACTERS_PATH, 'POST').length === 1 &&
          r4Requests(ctx, info, ctx.CHARACTERS_PATH, 'GET').length === 0,
        'S5：限定角色旧 release 且 items=[] 仍报进度错误（不显示空态、单 POST/0 GET）',
      )
      ctx.assertClean(info, 'task61 限定角色旧 release 空项')
    } finally {
      await context.close()
    }
  }

  /* ---- S6：限定出场同版越界 questId（混合合法+越界）→ 整包拒绝、无行、仅进度按钮、不 GET；退出恢复普通 GET ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(true, { [release]: [R4_QUEST] }),
    })
    let appPostCount = 0
    await context.route(`**${ctx.APPEARANCES_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'POST') {
        appPostCount += 1
        await r4FulfillJson(route, {
          release,
          version: fixture.version,
          total: 2,
          page: 1,
          items: [
            {
              questId: R4_QUEST,
              questName: '如何加入双剑师行会',
              chapterId: 69,
              chapterTitle: '双剑师任务',
              lines: 20,
              beat: 4,
            },
            {
              questId: R4_INCOMPLETE_QUEST,
              questName: '悄然声息的双剑师',
              chapterId: 69,
              chapterTitle: '双剑师任务',
              lines: 20,
              beat: 6,
            },
          ],
        })
        return
      }
      await route.continue()
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      await r4OpenCharacterBrowser(ctx, page, { searchName: '隆沃尔德' })
      const manifestBefore = r4Requests(ctx, info, '/story/manifest.json').length
      const catalogBefore = r4Requests(ctx, info, `/story/${release}/catalog.json`).length
      const hashBefore = ctx.currentHash(page)
      const appearBtn = page.locator('.char-row[data-char-name="隆沃尔德"] [data-testid="character-appearances"]')
      const postRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'POST' && r.status() === 200,
        { timeout: 20000 },
      )
      await appearBtn.click()
      await postRespP
      await r4WaitAppearancesSettled(page)
      await page.locator('[data-testid="appearance-error"]').waitFor({ state: 'visible', timeout: 10000 })
      await r4Sleep(150)
      const errorEl = page.locator('[data-testid="appearance-error"]')
      const panel = page.locator('.appearance-panel')
      ctx.check(
        ctx.normalizeWhitespace(await errorEl.locator('.appearance-error-title').innerText()) === '已完成范围无效' &&
          ctx.normalizeWhitespace(await errorEl.locator('.appearance-error-desc').innerText()) ===
            '出场任务包含当前已完成范围之外的任务；请重新载入目录后再试，或退出只看已完成。',
        'S6：限定出场同版越界 questId（混合合法+越界）→ 整包拒绝「已完成范围无效 / 超出已完成范围」',
        JSON.stringify({
          title: await errorEl.locator('.appearance-error-title').innerText(),
          desc: await errorEl.locator('.appearance-error-desc').innerText(),
        }),
      )
      const panelText = await panel.innerText()
      ctx.check(
        (await page.locator('.appearance-row-item').count()) === 0 &&
          (await page.locator('.appearance-row').count()) === 0 &&
          (await panel.getAttribute('data-total')) === '0' &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="appearance-total"]').innerText()) === '出场任务未载入' &&
          !panelText.includes('如何加入双剑师行会') &&
          !panelText.includes('悄然声息的双剑师') &&
          !panelText.includes('65638'),
        'S6：越界出场响应整包拒绝：合法/越界行均不展示（data-total=0、footer 出场任务未载入）',
        JSON.stringify({ rows: await page.locator('.appearance-row-item').count(), total: await panel.getAttribute('data-total') }),
      )
      ctx.check(
        (await page.locator('[data-testid="appearance-progress-reload"]').count()) === 1 &&
          (await page.locator('[data-testid="appearance-progress-exit"]').count()) === 1 &&
          (await page.locator('[data-testid="appearance-retry"]').count()) === 0,
        'S6：越界出场进度错误仅提供重新载入目录/退出只看已完成（无普通重试）',
      )
      const appPosts = r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'POST')
      const body = r4PostBody(appPosts[0])
      ctx.check(
        appPosts.length === 1 &&
          appPostCount === 1 &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET').length === 0 &&
          r4RequestQuery(appPosts[0]).get('speaker') === '隆沃尔德' &&
          r4RequestQuery(appPosts[0]).get('page') === '1' &&
          JSON.stringify(body) === JSON.stringify({ release, questIds: [R4_QUEST] }),
        'S6：越界出场仅 1 次 POST（保留 speaker/page，body={release,questIds:[65637]}）、0 GET',
        JSON.stringify({ methods: r4Requests(ctx, info, ctx.APPEARANCES_PATH).map((e) => e.method), body }),
      )
      await r4Sleep(350)
      ctx.check(
        appPostCount === 1 &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET').length === 0 &&
          r4Requests(ctx, info, '/story/manifest.json').length === manifestBefore &&
          r4Requests(ctx, info, `/story/${release}/catalog.json`).length === catalogBefore &&
          ctx.currentHash(page) === hashBefore &&
          (await page.locator('.char-dialog').isVisible()) &&
          (await page.locator('.appearance-panel').isVisible()) &&
          (await page.locator('.sr-root').count()) === 0,
        'S6：越界出场不自动重试/不触发目录重载/不导航/不关闭弹层；无自动重载',
        JSON.stringify({ appPostCount, hash: ctx.currentHash(page) }),
      )
      /* 退出只看已完成 → 普通 GET 重载 4 项 */
      const exitGetP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'GET' && r.status() === 200,
        { timeout: 20000 },
      )
      await page.locator('[data-testid="appearance-progress-exit"]').click()
      await exitGetP
      await r4WaitAppearancesSettled(page)
      const rows = await r4ReadAppearanceRows(page)
      ctx.check(
        rows.length === 4 &&
          (await panel.getAttribute('data-completed-only')) === 'false' &&
          (await panel.getAttribute('data-release')) === release &&
          (await page.locator('[data-testid="progress-toggle"]').getAttribute('aria-pressed')) === 'false' &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'POST').length === 1 &&
          r4Requests(ctx, info, ctx.APPEARANCES_PATH, 'GET').length === 1,
        'S6：越界出场错误内点退出只看已完成 → 自动普通 GET 重载 4 项（POST×1 + GET×1）',
        JSON.stringify({ rows: rows.map((row) => row.questId), methods: r4Requests(ctx, info, ctx.APPEARANCES_PATH).map((e) => e.method) }),
      )
      await ctx.shot(page, 'r4-appearance-oob-exit-recovered')
      ctx.assertClean(info, 'task61 限定出场越界 questId')
    } finally {
      await context.close()
    }
  }
}

async function runRound4Mobile(ctx, fixture) {
  console.log('\n  ── 四轮移动端（390px）：进度管理/角色出场键盘导航、焦点/Esc 层级、触控尺寸与无溢出 ──')
  const { release } = fixture
  const activeInfo = (page) =>
    page.evaluate(() => {
      const el = document.activeElement
      return {
        cls: String(el?.className || ''),
        testid: el?.getAttribute?.('data-testid') || '',
        row: el?.closest?.('.char-row')?.getAttribute('data-char-name') || '',
      }
    })
  const boxOf = (page, selector) =>
    page.evaluate((sel) => {
      const el = document.querySelector(sel)
      if (!el) return null
      const rect = el.getBoundingClientRect()
      return { w: Math.round(rect.width), h: Math.round(rect.height) }
    }, selector)

  /* ---- Mobile-1：进度管理 390px 键盘操作（筛选/勾选/预览/前置 Space/确认/撤销/Esc 层级/触控） ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 390, height: 844 }, { mobile: true })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await ctx.assertNoOverflow(page, '四轮移动首页', 390)
      const openBtn = page.locator('[data-testid="progress-manager-open"]')
      await openBtn.focus()
      await page.keyboard.press('Enter')
      const dialog = page.locator('[data-testid="progress-manager"]')
      await dialog.waitFor({ state: 'visible', timeout: 10000 })
      await page.waitForFunction(
        () => document.activeElement?.getAttribute('data-testid') === 'manager-filter',
        null,
        { timeout: 8000 },
      )
      ctx.check((await activeInfo(page)).testid === 'manager-filter', 'Mobile-1：键盘 Enter 打开进度管理后焦点落在筛选框')
      await r4WaitManagerPrereqSettled(page)
      await ctx.assertNoOverflow(page, '四轮移动进度管理', 390)
      let trapped = true
      for (let i = 0; i < 24; i += 1) {
        await page.keyboard.press('Tab')
        const inside = await page.evaluate(() => {
          const root = document.querySelector('[data-testid="progress-manager"]')
          return !!root && root.contains(document.activeElement)
        })
        if (!inside) {
          trapped = false
          break
        }
      }
      ctx.check(trapped, 'Mobile-1：进度管理 Tab 焦点循环留在 dialog 内（24 次）')
      await page.locator('[data-testid="manager-filter"]').fill('65638')
      await r4Sleep(180)
      const taskCheck = page.locator('[data-testid="manager-task-check"][data-quest-id="65638"]')
      await taskCheck.focus()
      await page.keyboard.press('Space')
      await r4Sleep(150)
      ctx.check(
        ctx.normalizeWhitespace(await page.locator('[data-testid="manager-selected-count"]').innerText()) === '已选 1 项',
        'Mobile-1：键盘 Space 勾选任务后已选 1 项',
      )
      const previewBtn = page.locator('[data-testid="manager-preview"]')
      await previewBtn.focus()
      await page.keyboard.press('Enter')
      await page.locator('[data-testid="manager-preview"][data-operation="mark"]').waitFor({ state: 'visible', timeout: 10000 })
      await r4WaitManagerPrereqSettled(page)
      const prereqCheck = page.locator('[data-testid="manager-prereq-check"][data-quest-id="65637"]')
      ctx.check((await prereqCheck.isChecked()) === false, 'Mobile-1：移动预览中前置建议默认未勾选')
      await prereqCheck.focus()
      await page.keyboard.press('Space')
      await r4Sleep(150)
      ctx.check(
        (await prereqCheck.isChecked()) === true &&
          ctx.normalizeWhitespace(await page.locator('[data-testid="manager-confirm"]').innerText()) === '确认标记 2 项',
        'Mobile-1：键盘 Space 勾选前置后确认按钮变「确认标记 2 项」',
      )
      const previewSizes = await page.evaluate(() => {
        const box = (sel) => {
          const el = document.querySelector(sel)
          if (!el) return null
          const rect = el.getBoundingClientRect()
          return { w: Math.round(rect.width), h: Math.round(rect.height) }
        }
        return {
          confirm: box('[data-testid="manager-confirm"]'),
          cancel: box('[data-testid="manager-cancel"]'),
          close: box('[data-testid="progress-manager-close"]'),
        }
      })
      ctx.check(
        previewSizes.confirm && previewSizes.confirm.h >= 44 && previewSizes.cancel && previewSizes.cancel.h >= 44,
        'Mobile-1：预览确认/返回按钮触控高度 ≥44px',
        JSON.stringify(previewSizes),
      )
      await ctx.shot(page, 'r4-mobile-manager-preview')
      await page.locator('[data-testid="manager-confirm"]').focus()
      await page.keyboard.press('Enter')
      await r4WaitManagerResult(page, '已标记完成 2 项任务')
      let state = await r4StoredIds(ctx, page, release)
      ctx.check(
        JSON.stringify(state.ids) === JSON.stringify([R4_QUEST, R4_INCOMPLETE_QUEST]),
        'Mobile-1：键盘 Enter 确认批量标记选中 65638 + 前置 65637',
        JSON.stringify(state.ids),
      )
      const listSizes = await page.evaluate(() => {
        const box = (sel) => {
          const el = document.querySelector(sel)
          if (!el) return null
          const rect = el.getBoundingClientRect()
          return { w: Math.round(rect.width), h: Math.round(rect.height) }
        }
        return {
          preview: box('[data-testid="manager-preview"]'),
          unmark: box('[data-testid="manager-preview-unmark"]'),
          close: box('[data-testid="manager-close"]'),
          undo: box('[data-testid="manager-undo-batch"]'),
        }
      })
      ctx.check(
        listSizes.preview &&
          listSizes.preview.h >= 44 &&
          listSizes.unmark &&
          listSizes.unmark.h >= 44 &&
          listSizes.close &&
          listSizes.close.h >= 44 &&
          listSizes.undo &&
          listSizes.undo.h >= 44,
        'Mobile-1：列表预览/撤销/关闭/本次撤销按钮触控高度 ≥44px',
        JSON.stringify(listSizes),
      )
      const undoBtn = page.locator('[data-testid="manager-undo-batch"]')
      await undoBtn.focus()
      await page.keyboard.press('Enter')
      await r4WaitManagerResult(page, '已撤销本次批量操作')
      state = await r4StoredIds(ctx, page, release)
      ctx.check(JSON.stringify(state.ids) === JSON.stringify([]), 'Mobile-1：键盘 Enter 触发仅撤销本次批量操作回空', JSON.stringify(state.ids))

      /* Esc 层级：预览 Esc→列表并回焦预览按钮；列表 Esc→关闭面板并回焦入口 */
      await page.locator('[data-testid="manager-filter"]').fill('65638')
      await r4Sleep(170)
      const check2 = page.locator('[data-testid="manager-task-check"][data-quest-id="65638"]')
      await check2.focus()
      await page.keyboard.press('Space')
      await r4Sleep(150)
      await page.locator('[data-testid="manager-preview"]').focus()
      await page.keyboard.press('Enter')
      await page.locator('[data-testid="manager-preview"][data-operation="mark"]').waitFor({ state: 'visible', timeout: 10000 })
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('[data-testid="manager-preview-title"]'), null, { timeout: 8000 })
      await r4Sleep(160)
      ctx.check(
        (await page.locator('[data-testid="manager-list"]').isVisible()) &&
          (await activeInfo(page)).testid === 'manager-preview',
        'Mobile-1：预览中 Esc 仅返回列表并回焦「预览批量标记」',
        JSON.stringify(await activeInfo(page)),
      )
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('[data-testid="progress-manager"]'), null, { timeout: 8000 })
      await r4Sleep(160)
      ctx.check(
        (await activeInfo(page)).testid === 'progress-manager-open',
        'Mobile-1：列表 Esc 关闭面板并回焦「管理进度」入口',
        JSON.stringify(await activeInfo(page)),
      )
      ctx.assertClean(info, 'task61 移动进度管理键盘')
    } finally {
      await context.close()
    }
  }

  /* ---- Mobile-2：角色出场 390px 键盘：进入/触控/行高/Esc 回退/行 Enter 精确定位 ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 390, height: 844 }, { mobile: true })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      const entry = page.locator('.ex-char-entry[data-testid="character-entry"]')
      await ctx.waitCharactersResponse(page, async () => {
        await entry.focus()
        await page.keyboard.press('Enter')
      })
      await ctx.waitCharactersSettled(page)
      await ctx.waitCharactersResponse(page, async () => {
        await page.locator('.char-search-input').focus()
        await page.locator('.char-search-input').fill('隆沃尔德')
        await page.locator('.char-search-input').press('Enter')
      })
      await ctx.waitCharactersSettled(page)
      const appearBtn = page.locator('.char-row[data-char-name="隆沃尔德"] [data-testid="character-appearances"]')
      await appearBtn.waitFor({ state: 'visible', timeout: 8000 })
      const btnBox = await boxOf(page, '.char-row[data-char-name="隆沃尔德"] [data-testid="character-appearances"]')
      ctx.check(
        btnBox && btnBox.w >= 44 && btnBox.h >= 44 &&
          (await appearBtn.getAttribute('aria-label')) === '按任务浏览「隆沃尔德」的出场',
        'Mobile-2：390px 下「按任务」入口触控 ≥44×44 且 aria 完整',
        JSON.stringify(btnBox),
      )
      const appearRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'GET',
        { timeout: 20000 },
      )
      await appearBtn.focus()
      await page.keyboard.press('Enter')
      await appearRespP
      await r4WaitAppearancesSettled(page)
      await r4Sleep(150)
      ctx.check(
        (await activeInfo(page)).testid === 'appearance-back',
        'Mobile-2：键盘 Enter 进入出场视图后焦点落「返回角色列表」',
        JSON.stringify(await activeInfo(page)),
      )
      const rowBoxes = await page.evaluate(() =>
        Array.from(document.querySelectorAll('[data-testid="appearance-item"]')).map((el) => {
          const rect = el.getBoundingClientRect()
          return { w: Math.round(rect.width), h: Math.round(rect.height) }
        }),
      )
      ctx.check(
        rowBoxes.length === 4 && rowBoxes.every((box) => box.h >= 60),
        'Mobile-2：出场任务行高度 ≥60px（4 行）',
        JSON.stringify(rowBoxes),
      )
      const backBox = await boxOf(page, '[data-testid="appearance-back"]')
      ctx.check(backBox && backBox.h >= 44, 'Mobile-2：返回角色列表按钮触控高度 ≥44px', JSON.stringify(backBox))
      await ctx.assertNoOverflow(page, '四轮移动出场列表', 390)
      await ctx.shot(page, 'r4-mobile-appearances')

      /* Esc 层级：出场视图 Esc → 角色列表并回焦原「按任务」按钮；再 Esc → 关闭弹层回入口 */
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('.appearance-panel'), null, { timeout: 8000 })
      await r4Sleep(180)
      let active = await activeInfo(page)
      ctx.check(
        (await page.locator('.char-dialog').getAttribute('data-view')) === 'characters' &&
          active.cls.includes('char-appear-btn') &&
          active.row === '隆沃尔德',
        'Mobile-2：出场视图 Esc 返回角色列表并回焦原「按任务」入口',
        JSON.stringify(active),
      )
      await page.keyboard.press('Escape')
      await ctx.waitDialogClosed(page)
      await r4Sleep(160)
      ctx.check(
        (await activeInfo(page)).testid === 'character-entry',
        'Mobile-2：角色列表 Esc 关闭弹层并回焦角色入口',
        JSON.stringify(await activeInfo(page)),
      )

      /* 重新进入：行 Enter 精确跳读 65638 beat3 → 第 4 行 */
      await ctx.waitCharactersResponse(page, async () => {
        await entry.focus()
        await page.keyboard.press('Enter')
      })
      await ctx.waitCharactersSettled(page)
      await ctx.waitCharactersResponse(page, async () => {
        await page.locator('.char-search-input').fill('隆沃尔德')
        await page.locator('.char-search-input').press('Enter')
      })
      await ctx.waitCharactersSettled(page)
      const entryRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'GET',
        { timeout: 20000 },
      )
      await page.locator('.char-row[data-char-name="隆沃尔德"] [data-testid="character-appearances"]').focus()
      await page.keyboard.press('Enter')
      await entryRespP
      await r4WaitAppearancesSettled(page)
      const targetRow = page.locator('.appearance-row-item[data-quest-id="65638"] [data-testid="appearance-item"]')
      await targetRow.focus()
      await page.keyboard.press('Enter')
      await ctx.waitForReader(page, { questName: '悄然声息的双剑师' })
      await ctx.waitDialogClosed(page)
      await page.waitForFunction(
        (expected) => window.location.hash === expected,
        `#story/65638/3/${release}`,
        { timeout: 12000 },
      )
      await ctx.waitForLocator(page, ['已定位到指定行', '第 4 行'])
      ctx.check(
        (await page.locator('.sr-article .is-located, .sr-beat.is-located').count()) > 0,
        'Mobile-2：移动键盘 Enter 出场行精确跳读第 4 行',
      )
      ctx.assertClean(info, 'task61 移动角色出场键盘')
    } finally {
      await context.close()
    }
  }

  /* ---- Mobile-3：390px 出场分页触控键盘（贾可 21 项/2 页） ---- */
  {
    const context = await ctx.createContext(ctx.browser, { width: 390, height: 844 }, { mobile: true })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await ctx.gotoHome(page)
      await ctx.waitExploreReady(page)
      await r4OpenCharacterBrowser(ctx, page, { searchName: '贾可' })
      const appearRespP = page.waitForResponse(
        (r) => isR4AppearancesResponse(r) && r.request().method() === 'GET',
        { timeout: 20000 },
      )
      await page.locator('.char-row[data-char-name="贾可"] [data-testid="character-appearances"]').click()
      await appearRespP
      await r4WaitAppearancesSettled(page)
      const paginationSizes = await page.evaluate(() => {
        const box = (sel) => {
          const el = document.querySelector(sel)
          if (!el) return null
          const rect = el.getBoundingClientRect()
          return { w: Math.round(rect.width), h: Math.round(rect.height) }
        }
        return { prev: box('[data-testid="appearance-prev"]'), next: box('[data-testid="appearance-next"]') }
      })
      ctx.check(
        paginationSizes.prev && paginationSizes.prev.h >= 44 && paginationSizes.prev.w >= 44 &&
          paginationSizes.next && paginationSizes.next.h >= 44 && paginationSizes.next.w >= 44,
        'Mobile-3：390px 出场分页上一页/下一页触控 ≥44×44',
        JSON.stringify(paginationSizes),
      )
      await ctx.assertNoOverflow(page, '四轮移动出场分页第 1 页', 390)
      const page2P = page.waitForResponse(
        (r) =>
          isR4AppearancesResponse(r) &&
          r.request().method() === 'GET' &&
          new URL(r.url()).searchParams.get('page') === '2',
        { timeout: 20000 },
      )
      await page.locator('[data-testid="appearance-next"]').focus()
      await page.keyboard.press('Enter')
      await page2P
      await r4WaitAppearancesSettled(page)
      const rows = await r4ReadAppearanceRows(page)
      ctx.check(
        rows.length === 1 && rows[0].order === 21 && rows[0].questId === 69500 && rows[0].beat === 55,
        'Mobile-3：键盘 Enter 下一页 → 贾可第 2 页仅 69500（order21/beat55）',
        JSON.stringify(rows),
      )
      await ctx.assertNoOverflow(page, '四轮移动出场分页第 2 页', 390)
      await ctx.shot(page, 'r4-mobile-appearances-page2')
      await ctx.assertClean(info, 'task61 移动出场分页触控')
    } finally {
      await context.close()
    }
  }
}

async function runRound4ReaderChoices(ctx, fixture) {
  console.log('\n  ── 四轮阅读器选项回归（StoryChoices 拆分后选择器/行为不变）：65637/67669/限定 ----')
  const { release, completedQuest } = fixture

  /* 普通模式：65637「是/否」+ 67669 多组/无选项 kind2 + 纯静态无交互 */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await page.goto(`${ctx.baseUrl}#story/${R4_QUEST}/4/${release}`, { waitUntil: 'load' })
      await ctx.waitForReader(page, { questName: completedQuest.name })
      await ctx.waitForLocator(page, ['已定位到指定行', '第 5 行'])
      const box = page.locator('.sr-choice[data-beat-index="3"] [data-testid="choice-options"]')
      await box.waitFor({ state: 'visible', timeout: 12000 })
      const texts = await box
        .locator('[data-testid="choice-option"]')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      ctx.check(
        JSON.stringify(texts) === JSON.stringify(['是', '否']),
        'R4-choice：65637 beat3 题干下显示原始选项「是」「否」',
        JSON.stringify(texts),
      )
      ctx.check(
        (await box.getAttribute('class')).includes('sr-choices') &&
          (await box.getAttribute('data-beat')) === '3' &&
          ctx.normalizeWhitespace(await box.locator('[data-testid="choice-options-note"]').innerText()) ===
            '选项来自原始文本，仅列出明确选项；条件与分支未还原，不影响正文阅读。',
        'R4-choice：选项容器 class/data-beat 与说明文案保持不变',
      )
      ctx.check(
        (await box.locator('button, a, input, select, textarea, [role="button"], [tabindex]').count()) === 0,
        'R4-choice：选项为纯静态展示（无按钮/链接/输入/可聚焦元素）',
      )
      const orderOk = await page.evaluate(() => {
        const card = document.querySelector('.sr-choice[data-beat-index="3"]')
        const text = card?.querySelector('.sr-text')
        const choices = card?.querySelector('[data-testid="choice-options"]')
        return Boolean(text && choices && text.compareDocumentPosition(choices) & Node.DOCUMENT_POSITION_FOLLOWING)
      })
      ctx.check(orderOk === true, 'R4-choice：选项仍位于题干 .sr-text 之后')
      ctx.check(
        r4Requests(ctx, info, `/story/choices/${release}/65637.json`, 'GET').length === 1,
        'R4-choice：65637 choices 每 (release,quest) 请求一次',
        String(r4Requests(ctx, info, `/story/choices/${release}/65637.json`, 'GET').length),
      )
      await page.goto(`${ctx.baseUrl}#story/67669/2/${release}`, { waitUntil: 'load' })
      await ctx.waitForReader(page, { questName: '金碟游乐场的新节目' })
      await ctx.waitForLocator(page, ['已定位到指定行', '第 3 行'])
      const box2 = page.locator('.sr-choice[data-beat-index="2"] [data-testid="choice-options"]')
      await box2.waitFor({ state: 'visible', timeout: 12000 })
      const opts2 = await box2
        .locator('[data-testid="choice-option"]')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      ctx.check(
        JSON.stringify(opts2) === JSON.stringify(['知道了！', '确认至今为止收集到的证词及证据', '取消']),
        'R4-choice：67669 beat2 显示 3 个选项（重构后多组加载正常）',
        JSON.stringify(opts2),
      )
      await page.goto(`${ctx.baseUrl}#story/67669/143/${release}`, { waitUntil: 'load' })
      await ctx.waitForReader(page, { questName: '金碟游乐场的新节目' })
      await ctx.waitForLocator(page, ['已定位到指定行', '第 144 行'])
      await r4Sleep(450)
      const beat143 = page.locator('.sr-choice[data-beat-index="143"]')
      const allBeats = await page
        .locator('[data-testid="choice-options"]')
        .evaluateAll((els) => els.map((el) => el.getAttribute('data-beat')))
      ctx.check(
        (await beat143.count()) === 1 &&
          (await beat143.locator('[data-testid="choice-options"]').count()) === 0 &&
          JSON.stringify(allBeats) === JSON.stringify(['2', '126']),
        'R4-choice：67669 无选项 kind2 beat143 不渲染；选项只在 beat2/126',
        JSON.stringify(allBeats),
      )
      ctx.assertClean(info, 'task61 阅读器选项重构回归')
    } finally {
      await context.close()
    }
  }

  /* 限定模式：已完成任务选项仍显示；未完成深链 gate 不挂载阅读器/不泄漏选项；无 65638 choices 请求 */
  {
    const context = await ctx.createContext(ctx.browser, { width: 1440, height: 900 })
    await ctx.seedStorageBeforeLoad(context, {
      [R4_PROGRESS_KEY]: r4ProgressValue(true, { [release]: [R4_QUEST] }),
    })
    const { page, info } = await ctx.newTestPage(context)
    try {
      await page.goto(`${ctx.baseUrl}#story/${R4_QUEST}/4/${release}`, { waitUntil: 'load' })
      await ctx.waitForReader(page, { questName: completedQuest.name })
      const box = page.locator('.sr-choice[data-beat-index="3"] [data-testid="choice-options"]')
      await box.waitFor({ state: 'visible', timeout: 12000 })
      const text = await box.locator('[data-testid="choice-option"]').allInnerTexts()
      const root = page.locator('.sr-root[data-testid="reader-root"]')
      ctx.check(
        JSON.stringify(text.map((item) => item.trim())) === JSON.stringify(['是', '否']) &&
          (await root.getAttribute('data-progress-enabled')) === 'true' &&
          (await root.getAttribute('data-progress-bound')) === 'true',
        'R4-choice：限定模式已完成任务 65637 选项仍正常显示',
        JSON.stringify(text),
      )
      await page.goto(`${ctx.baseUrl}#story/${R4_INCOMPLETE_QUEST}`, { waitUntil: 'load' })
      await ctx.waitStoryGate(page, 'locked')
      await r4Sleep(350)
      ctx.check(
        (await page.locator('.sr-root').count()) === 0 &&
          (await page.locator('[data-testid="choice-options"]').count()) === 0 &&
          r4Requests(ctx, info, `/story/choices/${release}/${R4_INCOMPLETE_QUEST}.json`, 'GET').length === 0,
        'R4-choice：限定模式未完成 65638 深链被 gate 拦截，不加载/不显示选项',
      )
      ctx.assertClean(info, 'task61 限定模式阅读器选项隔离')
    } finally {
      await context.close()
    }
  }
}

async function runRound4(ctx) {
  console.log(`\n[${ctx.sectionIndex}/${ctx.totalSections}] 四轮回归：角色出场与精确跳读、进度管理批量预览/撤销、同名分支与未知前置、限定隔离、移动键盘`)
  const fixture = await loadRound4Fixture(ctx)
  if (r4StageEnabled('api')) await runRound4AppearancesApi(ctx, fixture)
  if (r4StageEnabled('prereqs')) await runRound4PrereqsData(ctx, fixture)
  if (r4StageEnabled('appearances')) await runRound4AppearancesUi(ctx, fixture)
  if (r4StageEnabled('manager')) await runRound4ManagerUi(ctx, fixture)
  if (r4StageEnabled('scope')) await runRound4ScopeUi(ctx, fixture)
  if (r4StageEnabled('mobile')) await runRound4Mobile(ctx, fixture)
  if (r4StageEnabled('reader')) await runRound4ReaderChoices(ctx, fixture)
}

export { runRound4 }
