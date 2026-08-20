## 2. 数据源策略（已确定）

### 2.1 采用的数据源

| 源 | 类型 | 提供什么 | 获取方式 |
|---|---|---|---|
| **Domain API** | 官方 API，自助免费层 | 在售房源、价格、房型、代理商；AVM 估价；学校数据 | `developer.domain.com.au` 注册即得 `Agents & Listings` + `Properties & Locations` |
| **Victorian Property Sales Report** | 政府开放数据 | 各 suburb 真实成交中位价、按房型拆分、近 10 年年度中位价、季度趋势 | `discover.data.vic.gov.au`，季度发布 CSV/Excel |
| **City of Melbourne Open Data** | 政府开放数据，带 API | 规划、交通、设施、人口统计（200+ 数据集）| `data.melbourne.vic.gov.au` |
| **Vicmap（GeoServer WFS）** | 政府开放数据，CC BY 4.0，匿名可访问 | 地块与土地面积、规划分区与叠加层、道路等级、火车站 | `opendata.maps.vic.gov.au/geoserver/wfs`，同一套点查换图层 |
| **维州公立学校学区** | 政府开放数据，CC BY 4.0 | Year 7 学区边界（GeoJSON） | `education.vic.gov.au` 年度 ZIP，11MB，不进版本库 |

**Vicmap 那一行是四件事共用一个机制**：`v_parcel_mp` 查地块面积、`plan_zone` 与
`plan_overlay` 查规划、`tr_road` 查所临道路等级、`vmlite_tr_rail_station` 查最近火车站。
它们都是**登记事实**，所以走查表而不是让 agent 去搜——实测拿地址去搜索引擎，返回的
是同一条街上另一个门牌号的面积，数量级对、格式对、不报错。

⚠️ **电车与公交不在 Vicmap 上**（只有火车站），它们在 PTV 的 GTFS 里，是另一条要
入库的管线。所以 `get_transport_access` 必须在返回值里说出这个边界，否则「附近没有
车站」会被读成「这里没有公共交通」。

### 2.2 明确排除的数据源

**`realestate.com.au` 与 `property.com.au`（均属 REA Group）—— 不抓取。** 三条理由叠加：

1. ToS 明确禁止任何自动化手段访问、抓取、索引站点内容
2. 站点由 Kasada 反爬保护，绕过属于规避主动技术控制
3. REA 有在联邦法院起诉竞争对手抓取数据的实际记录（被告包括 Domain）

对一个**公开在 GitHub 上、给澳洲雇主看**的简历项目，这个风险不成比例——墨尔本房产科技圈子小，REA 本身就是主要雇主。

**Cotality（原 CoreLogic Australia）—— 不作为架构依赖。** 面向企业客户的商务合同模式，个人项目大概率无法获取。若考虑付费数据，先取得报价再评估，不要预设可用。

### 2.3 这如何改变了核心亮点

原方案的"自愈爬虫"失去了主要理由——唯一值得抓的站点恰好不能抓。替代的核心亮点是：

> **多源信号对账（multi-source signal reconciliation）——在互相冲突的证据下做估值判断**

三个源天然会矛盾：Domain 给**挂牌要价**，Domain AVM 给**算法估价**，维州政府数据给**同区真实成交中位价与趋势**。当要价高于区域中位价 20%、AVM 却说合理、而该区近两季在跌时，需要真正的判断——是房源本身有溢价理由，是挂高等砍价，还是 AVM 用了过时可比样本。

**自愈能力保留了一小块**：维州政府季度数据的 CSV 列名/格式在版本间会变，这是合法、真实、适合自愈修复的场景（见 3.2）。

