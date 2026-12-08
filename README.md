<div align="center">

<h1>SpiritAtlas</h1>

<p><b>酒类知识库的可信数据层</b></p>

<p>
  <a href="LICENSE"><img alt="license" src="https://img.shields.io/badge/license-MIT-2f7d6b?style=for-the-badge"></a>
  <img alt="node" src="https://img.shields.io/badge/node-%E2%89%A5%2020-1a1f27?style=for-the-badge">
  <img alt="tests" src="https://img.shields.io/badge/tests-21-2f7d6b?style=for-the-badge">
  <img alt="deps" src="https://img.shields.io/badge/runtime_deps-0-1a1f27?style=for-the-badge">
  <img alt="tools" src="https://img.shields.io/badge/dsh_tools-11-d98e32?style=for-the-badge">
</p>

<p>每条字段断言都能回到来源 URL、取得时间与原文定位。<br>冲突并列保留，缺值留空，未知坐标不写 0,0。</p>

</div>

![SpiritAtlas 功能总览](docs/preview.png)

可以做 DSH 插件（11 个宿主工具），也可以当普通 Node 库用。JavaScript 侧只用内置模块，Python 侧只用标准库，两侧都不需要联网。

<details>
<summary>目录</summary>

- [安装](#安装)
- [60 秒跑起来](#60-秒跑起来)
- [它解决什么](#它解决什么)
- [数据模型](#数据模型)
- [装完就有](#装完就有)
- [数据契约](#数据契约)
- [审计](#审计)
- [11 个工具](#11-个工具)
- [三种用法](#三种用法)
- [数据与许可](#数据与许可)
- [常见问题](#常见问题)
- [English](#english)

</details>

---

## 安装

前置：DeepSeek Harness，版本需支持插件 Bundle；本机 Node.js ≥ 20。**运行时零依赖**，不需要 `npm install`，不需要数据库，不需要联网。

两种安装方式，任选其一：

```bash
# 一、下载：直接 Download ZIP 解压，或克隆
git clone https://github.com/Ziangli540/dsh-spirit-atlas.git
```

1. 打开 **Plugins → Add plugin**，选中仓库目录；或者让 agent 调 `plugin_manager` 的 `install_bundle`，`target` 传仓库绝对路径。
2. 新开一个会话，看到 11 个 `atlas_*` 工具即为装好。
3. 第一次用先载种子：`atlas_seed {"dataset": "seed"}`，得到 45 个实体、42 条断言、12 个来源。

数据根默认 `~/DSH-Workbenches/spirit-atlas`，可在插件 `config.dataRoot` 改写。数据不在插件包里，升级插件不动你的库。

---

## 60 秒跑起来

仓库里没有任何构建步骤，克隆完直接跑：

```bash
npm test    # 12 + 6 + 3，三个测试文件，无外部依赖
```

想在代码里用，两行就够：

```javascript
import { AtlasStore, emptyDb, linkEvidence, search, audit } from 'dsh-spirit-atlas/lib';

const store = new AtlasStore('./my-atlas');
store.seedIfEmpty('./data/seed/seed.json');   // 9 国 12 款酒、45 个实体、12 个来源

const db = store.load();
db.claims = linkEvidence(db);

search(db, { query: '拉弗格' });   // [ { id: 'product-laphroaig-10', score: 108, ... } ]
audit(db).issue_count;             // 0
```

---

## 它解决什么

酒类数据散在品牌官网、产区法规、百科和商业数据库里，同一款酒的酒精度、年份、产区常年对不上。常规做法是挑一个权威值覆盖其他值，差异消失，也没人记得当初是谁推的。

这一层把字段存成只追加的断言，每条挂证据，证据指向来源与原文定位。两个来源不一致就并列保留并标 `conflicting`。拉弗格 10 年在不同市场标注的酒精度不同，库里两值并存，不挑一个当真理。

| 常见做法 | 这里的做法 |
|---|---|
| 挑权威值覆盖其他值 | 只追加；冲突并列，标 `conflicting` 并写限定条件 |
| 没数据就留空数组或 `null` | 缺值留空，无证据的断言在审计里单独计数 |
| 坐标缺失补 `0,0` | 不进点位层，不把国家级质心当酒厂坐标 |
| 统计直接给百分比 | 给分母、口径、数据版本与证据覆盖率 |

---

## 数据模型

![数据分层](docs/model.png)

实体只有稳定 ID 和类型，字段全部下沉到 claim。一条 claim 可以挂多条 evidence，指向不同来源；source 只登记元数据与再利用策略，不缓存正文和图片。

| 层 | 内容 | 约束 |
|---|---|---|
| `entities` | 类别、地点、产区、设施、品牌、酒款、版本 | 8 种类型，ID 稳定 |
| `names` | 多语名称与别名 | 带语言与名称类型 |
| `claims` | 字段断言（酒精度、年份、国别等） | 只追加，冲突并列，带单位 |
| `evidence` | 断言的原文定位与摘录 | 必须指向 source 与 claim |
| `sources` | 来源元数据 | URL、出版商、许可、再利用策略 |
| `relations` | 地理与品牌关系 | 谓词受控，可带有效期 |
| `geometries` | GeoJSON 几何 | WGS84，显式精度等级 |

---

## 装完就有

![种子库覆盖](docs/coverage.png)

随包种子覆盖 9 个国家的 12 款具体酒款，从单一麦芽、爱尔兰调和、朗姆、金酒到白酒与世涛。每款的酒精度、类别、国别都有官网定位，不是凑数的占位数据。

装完可以立刻试这几条：

```
atlas_search {"query": "拉弗格"}
atlas_entity {"entity_id": "product-moet-brut-imperial"}
atlas_compare {"entity_ids": ["product-laphroaig-10", "product-guinness-draught"]}
atlas_aggregate {"group_by": "category"}
```

---

## 数据契约

![工作流与契约闸](docs/pipeline.png)

仓库里有两种载荷形态，`schema_version` 都写 1，嵌套方式不同：

| 维度 | `engine` 形态 | `plugin` 形态 |
|---|---|---|
| 产出方 | `tools/atlas_ingest.py` 默认输出 | `atlas_import` 与 `atlas_seed` 接受 |
| 断言 | 嵌在 `entity.claims[]` | 顶层 `claims[]`，带 `entity_id` |
| 证据 | 嵌在 `claim.evidence[]` | 顶层 `evidence[]`，必须有 `evidence_id` |
| 几何 | 挂在 `entity.geometry` | `geometries[]` + `place_links[]` |
| 来源主键 | `id` | `source_id` |

把 `engine` 形态直接送进导入，断言与证据会整块丢失而导入仍然成功。这是本项目早期的真实缺陷。现在导入前必须过契约识别：

```json
{
  "contract": {
    "format": "engine",
    "engine_markers": ["顶层存在 source_key", "实体内含 claims 数组", "实体内含 geometry 对象"],
    "fatal": ["载荷是 engine 形态，先执行 tools/atlas_ingest.py --target plugin 转换"],
    "warnings": []
  },
  "incoming": { "entities": 60, "claims": 0, "evidence": 0 },
  "can_commit": false
}
```

`preview` 返回 `can_commit: false`，`applyPayload` 直接抛错，不做静默降级。转换只需加 `--target plugin`。

机器可读的契约在 [`schemas/payload.schema.json`](schemas/payload.schema.json)，实体的 `not` 规则会拒绝内嵌 `claims`、`evidence`、`geometry` 的写法。

---

## 审计

![审计](docs/audit.png)

六类缺陷各有独立判定口径，检出结果与覆盖率一起输出。审计只看本进程真实算出的东西，不依赖外部服务。

```
重复实体           type 与归一化名称相同的两条记录
无证据断言         claim 的 evidence_ids 为空
失效证据引用       evidence 指向不存在或已删除的来源
可疑酒精度         abv_percent 非数字、小于等于 0 或大于 96
零坐标             几何正好落在 0,0，多半是缺值被补零
夹具混入           is_test_fixture 为真的记录出现在发布库
```

审计不自动改写数据，只把可疑记录标出来交给人复核。`conflicting` 的断言留在库里，审计不判它错，只要求限定条件写清楚。

---

## 11 个工具

| 工具 | 作用 |
|---|---|
| `atlas_seed` | 载入随包种子或合成夹具 |
| `atlas_status` | 数据版本、覆盖、能力状态 |
| `atlas_search` | 多语检索，评分与命中原因 |
| `atlas_entity` | 实体档案、证据链、关系、几何 |
| `atlas_spatial` | 包围盒或参照点视野查询 |
| `atlas_compare` | 2 到 4 个实体的字段对比 |
| `atlas_aggregate` | 分组计数与证据覆盖率 |
| `atlas_evidence` | 断言到来源的完整链路 |
| `atlas_import` | 预览、提交、版本校验 |
| `atlas_export` | GeoJSON、CSV、Markdown |
| `atlas_audit` | 质量审计 |

---

## 三种用法

### 一、当普通 Node 库

```javascript
import { AtlasStore, applyPayload, linkEvidence, emptyDb, search, entityGet, audit } from 'dsh-spirit-atlas/lib';
import fs from 'node:fs';

const payload = JSON.parse(fs.readFileSync('examples/payload.example.json', 'utf8'));
const store = new AtlasStore('./my-atlas');

const { db } = applyPayload(emptyDb(), payload, { mode: 'import' });
store.save(db);

const live = store.load();
live.claims = linkEvidence(live);

console.log(search(live, { query: '示例' }));
console.log(entityGet(live, 'product-example-12').claim_status);
console.log(audit(live).issue_count);
```

从 GitHub 直装而未发 npm 时，把 `dsh-spirit-atlas/lib` 换成 `<仓库目录>/lib.js` 相对导入。

### 二、当 DSH 插件

DSH 的 bundle 从本地目录安装，不走 npm。克隆仓库后，在 DSH 里打开 **Plugins → Add plugin** 选中该目录，或让 agent 调 `plugin_manager` 的 `install_bundle`，`target` 传仓库绝对路径。新开会话能看到 11 个 `atlas_*` 工具即装好。

数据根默认 `~/DSH-Workbenches/spirit-atlas`，可在插件 `config.dataRoot` 改写。

### 三、批量取数（Python）

```bash
# 从 Open Brewery DB 公开 CSV 快照取数（带真实坐标）
python tools/atlas_ingest.py --obdb-dir examples/obdb --limit 60 --dump out/engine.json

# 写进引擎自带的 sqlite
python tools/atlas_ingest.py --payload out/engine.json --db out/atlas.db --commit

# 转成插件导入契约
python tools/atlas_ingest.py --obdb-dir examples/obdb --limit 60 --target plugin --dump out/plugin.json

# 渲染自包含静态图集（内嵌陆地轮廓，无外部请求）
python tools/atlas_report.py --db out/atlas.db --land data/geo/ne_110m_land.geojson --out out/atlas.html

# 引擎独立 CLI
python tools/spirit_atlas.py --db out/atlas.db demo
```

Python 3.9 及以上即可，不需要 pip 安装任何包。

---

## 目录结构

```
index.js              宿主插件入口，注册 11 个工具（apply(ctx, config)）
lib.js                纯库入口，无宿主依赖，47 个导出
src/store.js          原子存储、导入事务、数据版本、证据回链
src/contract.js       两种载荷形态的识别与提交前校验
src/search.js         多语归一、中文二元组、评分检索
src/geo.js            包围盒、点在多边形内、球面距离、网格索引
src/atlas.js          详情、视野、比较、聚合、证据、审计、导出、知识文章
schemas/              数据契约（JSON Schema draft-07）
data/seed/            随包种子：9 国 12 款酒、12 个官方来源、45 个实体
data/fixtures/        合成夹具，带 is_test_fixture，仅测试用
data/geo/             Natural Earth 110m 陆地轮廓（public domain）
tools/                批处理取数、静态图集渲染、引擎 CLI（Python 标准库）
examples/             最小导入示例与 Open Brewery DB CSV 样本
tests/                node:test 用例
docs/                 分层说明与配图
```

---

## 数据与许可

| 来源 | 内容 | 许可字段 |
|---|---|---|
| 品牌与酒厂官网 | 12 款酒的酒精度、类别、年份、产区 | `official-site-terms` |
| Natural Earth | 110m 陆地轮廓，用于静态图集 | public domain |
| Open Brewery DB | 60 家酿酒厂示例数据，含真实坐标 | MIT |
| 合成夹具 | 审计与导入测试用 | 无外部来源，带 `is_test_fixture` |

`sources` 层逐条记录 URL、出版商、许可与再利用策略。取用前请复核来源页面的当期条款，本项目只存元数据与必要摘录，不缓存图片与正文。

代码许可 MIT，见 [LICENSE](LICENSE)。

---

## 常见问题

**需要先装数据库吗？**
不需要。数据存成一个 JSON 文件，默认落在 `~/DSH-Workbenches/spirit-atlas/atlas.json`，写入用临时文件加重命名保证原子性。

**为什么不发 npm？**
DSH 的 bundle 只认本地目录安装，发 npm 解决不了安装问题。库入口 `dsh-spirit-atlas/lib` 保留着，将来发布也能用。

**能导入自己的数据吗？**
能。按 [`schemas/payload.schema.json`](schemas/payload.schema.json) 组织 JSON，先 `atlas_import` 的 `preview` 看有没有新增、重复或冲突，再带 `expected_revision` 提交。整批事务，失败不落盘。

**数据可以直接商用吗？**
代码是 MIT。数据要看来源：官网字段受各自条款约束，Open Brewery DB 是 MIT，Natural Earth 是公有领域。商用前按 `sources.license` 逐条复核。

**为什么没有完整的酒类百科？**
这一层提供的是数据契约与工具，不是数据集。种子只放 12 款能逐字段核对的酒做样板，规模靠使用者自己导入。

**跨平台吗？**
代码不依赖平台特性，但全部验证在 Windows 上完成，Linux 与 macOS 未实测。

---

## English

SpiritAtlas is a provenance-first data layer for spirits and wine knowledge bases. Every field is stored as an append-only claim backed by evidence pointing at a source URL and a locator inside that source. Conflicting values are kept side by side instead of being overwritten; missing values stay empty; unknown coordinates never become `0,0`.

It ships as a DSH plugin exposing 11 host tools, and the same data layer can be imported standalone from plain Node.js (`dsh-spirit-atlas/lib`). The JavaScript side depends only on Node built-ins; the Python tooling depends only on the standard library.

```bash
npm test
python tools/atlas_ingest.py --obdb-dir examples/obdb --limit 60 --target plugin --dump out/plugin.json
```

Two payload shapes exist. `engine` nests claims and evidence inside each entity; `plugin` keeps eight flat top-level arrays. Importing the former as the latter used to drop every claim silently while still reporting success, so `src/contract.js` now detects the shape and blocks the commit. Convert with `--target plugin`.

License: MIT. Seed data provenance and reuse policy are listed per source in `data/seed/seed.json` and summarized at the end of [LICENSE](LICENSE).
