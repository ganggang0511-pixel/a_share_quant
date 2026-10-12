# A-Share Quant Sniper & Microstructure Engine (A股量化微观订单流 & 集合竞价狙击系统)

面向中国 A 股市场的专业高频/微观量化分析与竞价狙击系统。融合**成交量价格分布 (VBP / POC 筹码密集峰)**、**日内逐笔大单扫货与主动买盘检测**，并在 **T日 09:25 秒级抓取开盘快照决断强买点**。

原生支持 **Docker 容器化一键部署**、**FastAPI 微服务**，可直接作为 **OpenClaw / AgentScope / Dify** 等 AI 智能体的核心量化工具。

---

## 🌟 核心量化策略

1. **宇宙池自适应筛选 (T-1日 15:40)**：
   - 风格可配：支持 `small_cap` (30亿~200亿中小盘高弹性题材)、`balanced` (均衡配置)、`large_cap` (大盘龙头)；
   - 剔除 ST、涨跌停、过热追高股；过滤低流动性僵尸股与天量力竭股。
2. **日内微观订单流 & POC 筹码密集峰**：
   - 基于分笔逐笔成交计算成交量分布（Volume by Price, VBP）；
   - 识别日内主力筹码换手核心成本线（POC 上沿）；
   - 自适应机构扫货识别（中小盘 >= 20万，大盘股 >= 50万）、同秒毫秒级拆单检测。
3. **09:25 集合竞价决断 (T日 09:25:05)**：
   - 秒级接入腾讯开盘快照；
   - 三重定量决断：**站上昨日 POC 上沿** + **竞价抢筹金额达标** + **良性高开区间 (+0.5% ~ +3.8%)**；
   - 综合打分 >= 75 分即输出为**确定性强买点**。

---

## 🚀 极速部署 (Docker Compose)

### 1. 拉取代码并启动
```bash
git clone https://github.com/<your-username>/a_share_quant.git
cd a_share_quant

# 启动 Docker 容器 (默认时区 Asia/Shanghai，端口 8000)
docker compose up -d --build
```

### 2. 访问 API 文档
- **Swagger UI 交互文档**: `http://<服务器IP>:8000/docs`
- **OpenAPI Schema 规范**: `http://<服务器IP>:8000/openapi.json`

---

## 🤖 智能体对接 (OpenClaw / AgentScope)

### OpenClaw / Dify / Coze 接入
在平台的 **Tools / Actions** 页面选择 **从 URL 导入 OpenAPI**，填入：
`http://<服务器IP>:8000/openapi.json`
智能体即可自动获得竞价决断、选股池查询、单票筹码诊断等能力。

### 核心 API 端点
- `GET /api/snipe`: 09:25 集合竞价决断排名（`score >= 75` 强信号）
- `GET /api/pool/latest`: 获取最新盘后候选股票池
- `POST /api/screen`: 异步触发盘后选股任务
- `GET /api/stock/{code}`: 实时分析单只股票订单流与 POC 筹码

---

## ⚙️ 配置文件说明 (`config/config.yaml`)

```yaml
POOL_STYLE: "small_cap"             # 选股风格: small_cap(中小盘) | balanced(均衡) | large_cap(大盘)
MIN_MARKET_CAP_YI: 30.0            # 最小流通市值 (亿元)
MAX_MARKET_CAP_YI: 200.0           # 最大流通市值 (亿元)
MIN_AMOUNT_YI: 2.0                 # 最小日成交额 (亿元)
SWEEP_MIN_AMOUNT_WAN_SMALL: 20.0   # 中小盘大单扫货判定线 (万元)
```
