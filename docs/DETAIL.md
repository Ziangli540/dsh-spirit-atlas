# 世界酒谱 SpiritAtlas

地图优先的酒类知识平台。用户在插件内检索酒款、酒厂、产区，读取档案与证据，做比较与地域统计；全部字段能回到来源 URL、取得时间与原文定位。

## 数据分层

| 层 | 内容 | 规则 |
|---|---|---|
| `entities` | 类别、地点、产区、设施、品牌、酒款、版本 | 稳定 ID，类型决定附加字段 |
| `names` | 多语名称与别名 | 语言、名称类型、来源 |
| `claims` | 字段断言（酒精度、类别、国别等） | 只追加，冲突并列，带单位与限定条件 |
| `evidence` | 断言的定位与摘录 | 必须指向来源与 claim |
| `sources` | 来源元数据 | URL、出版方、许可、再利用策略 |
| `relations` | 地理与品牌关系 | 谓词受控，可带有效期与 claim |
| `geometries` | GeoJSON 几何 | WGS84，精度等级，未知不写成 0,0 |

## 工具

| 工具 | 作用 |
|---|---|
| `atlas_seed` | 载入随包种子数据或合成夹具 |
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

## 数据口径

- 计数只代表本库收录，不表示全球产量、销量或市场份额。
- 酒精度按市场可能不同：拉弗格 10 年在种子数据中标记为 `conflicting` 并记录限定条件。
- 未知坐标不进入点位层；国家级记录不会被当成酒厂点位。
- 测试夹具带 `is_test_fixture=true`，审计会把它列为问题，不允许混入发布库。

## 限制

- 外部数据源（Wikidata、eAmbrosia）与 Web 地图面板尚未接入，`atlas_status` 明确列出。
- 导入只接受结构化 JSON，不做网页抓取。
- 媒体文件只存元数据与许可，不缓存图片。
