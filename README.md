# A-Share Quant Microstructure & Auction Sniper Engine (A股量化微观订单流 & 集合竞价跟踪系统)

面向中国 A 股市场的微观量化分析与竞价异动跟踪系统。结合**成交量价格分布 (VBP / POC 筹码密集峰)**、**主动买盘与大单扫货占比**，并在 **T日 09:25 秒级抓取开盘切片评估竞价强弱度**。

系统内置 **真实交易成本模型 (双边佣金+印花税+滑点)** 与 **向前纸面交易跟踪器 (Forward Paper Trading Tracker)**，原生支持 **Docker 容器化部署 (API + Cron 内置)** 与 **FastAPI 微服务 (支持 Token 鉴权)**，可无缝作为 **OpenClaw / AgentScope / Dify** 等 AI 智能体的量化分析 Tool。

---

## ⚠️ 方法论与数据源客观声明 (Methodology & Limitations)

1. **数据源粒度**：
   - 盘中与盘后分笔明细源自腾讯公开行情接口 (`qt.gtimg.cn`)，本质为 **3 秒聚合快照**（全天约 3600~4000 笔），非交易所原生毫秒级 Level-2 逐笔成交。
2. **验证模式（向前纸面交易）**：
   - 由于公开行情接口不提供历史微观分笔数据，本策略**无法进行严谨的纯历史回测**，采用**向前纸面交易（Forward Paper Trading）模式**：T-1 日 15:40 选股 $\rightarrow$ T 日 09:25 竞价决断、09:32–09:36 VWAP 买入 $\rightarrow$ T+1 日收盘卖出、16:00 结算（遵守 A 股 T+1 制度），累积 60~120 个交易日样本进行胜率、盈亏比与收益分布检验。
3. **真实成本考量**：
   - 任何短线高频策略脱离成本均无意义。系统默认扣除 **25 bps (0.25%)** 综合摩擦成本（双边佣金万2.5 + 卖出印花税万5 + 滑点15 bps），并判定不可成交场景：买入窗口内涨停买不进则跳过，T+1 一字跌停无法卖出则单独标记。

---

## 🌟 核心策略流水线

```
[T-1日 15:40] 全市场初筛 (800只) ──> 剔除ST/跌停/20日涨幅透支股 ──> 优选40只候选股
                                                                   │
                                                            拉取日内 3s 聚合切片
                                                                   │
                                                计算 POC 筹码密集峰 / 主动买入比 / 大单扫货占比
                                                                   │
                                                       严谨打分并存入 T-1 候选池
                                                                   │
[T日 09:25:03] ──> 腾讯 09:25 竞价快照 (按报价时间戳校验) ──> 评估 POC 站上/开盘幅度/竞价额占比 ──> 输出竞价评分 (≥75分为强信号)
                                                                   │
[T+1日 16:00] ──> 结算: T日 09:32-09:36 VWAP 买入 / T+1 收盘卖出 (扣除 25bps) ──> 记入 paper_trading_ledger.csv
```

### 1. 候选池自适应初筛 (T-1日 15:40)
- **风格配置**：`small_cap` (30亿~200亿中小盘)、`balanced` (均衡配置)、`large_cap` (大盘行业龙头)；
- **防追高接盘**：剔除过去 20 日涨幅透支严重 (>35%) 的标的，剔除深渊弱势阴跌股 (<-10%)，优选蓄势初升与温和放量题材；
- **换手活跃度**：中小盘要求换手率在 3.5% ~ 20.0% 区间，避免死水流动性与天量力竭盘。

### 2. 微观订单流与筹码密集峰 (POC) 评分模型 (100分)
- **POC 突破与筹码沉淀 (40分)**：
  - 收盘价有效突破日内成交量密集峰 POC 上沿 (25分)；
  - POC 筹码集中度 $\ge 15\%$ (15分，筹码沉淀扎实)。
- **真实大单扫货强度 (30分)**：
  - 计算大单扫货成交额占全天买盘金额的比例 (`sweep_ratio`)，摒弃无意义的扫货次数；
  - 扫货占比 $\ge 20\%$ (30分)；$\ge 12\%$ (20分)；$\ge 6\%$ (10分)。
- **主动买盘侵略性 (30分)**：
  - 主动买入比例 (`aggression_ratio`) $\ge 58\%$ (30分)；$\ge 52\%$ (20分)；$\ge 48\%$ (10分)。

### 3. 09:25 集合竞价决断 (T日 09:25)
- **快照有效性校验**：先等到 09:25:03 再抓取，之后每 2 秒重试、最多 15 次；以腾讯报价自带时间戳（`fields[30]`）判定，只有当日 09:25:00–09:29:59 的快照才算竞价结果。逐股校验：时间戳无效的标的单独标记 `数据有效=False`，不打分、不进结算（保留标记行供看板告警）；有效标的不足 85% 时整批告警；
- **三大决断维度**：
  1. 开盘价位于昨日 POC 上沿上方（35分，多头无阻力）；
  2. 竞价成交额 ÷ 近 5 日日均成交额 ≥ `AUCTION_AMOUNT_RATIO_THRESHOLD`（默认 1%，30分；快照无效时不得分）；
  3. 温和良性开盘区间 (+0.5% ~ +3.8%，35分，避免散户跟风超高开反杀）。
- **竞价综合评分 $\ge 75$ 分** 标记为强异动候选标的。

---

## 🚀 部署与运行

### 1. 本地快速运行 (Windows / Linux)
```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 复制环境配置模板
cp .env.example .env

# 3. 执行盘后选股 (生成候选池)
python run_all.py screener

# 4. 执行次日 09:25 集合竞价决断
python run_all.py sniper

# 5. 执行 T+1 纸面交易结算（T+1 日收盘后运行；默认 T = 上一交易日，也可指定 T 日）
#    需要 src/data/trade/sniper_result_{T-1}_exec_{T}.csv
python run_all.py tracker            # 或指定 T 日: python run_all.py tracker 20261012
```

### 2. 容器化部署 (Docker Compose)
容器已内置 `crontab` 调度（09:24:20 唤醒竞价、15:40 自动选股、16:00 T+1 结算）并同时常驻 `FastAPI` 微服务：
```bash
# 构建并后台运行
docker compose up -d --build

# 查看运行日志
docker compose logs -f
```

### 3. 服务器更新代码 (甲骨文云)
在 GitHub 上合并 PR 后，登录服务器执行更新。更新方式取决于部署方式，先确认当前用的是哪一种：
```bash
docker ps | grep ashare_quant_engine     # 有输出 → Docker 部署
crontab -l | grep a_share_quant          # 有输出 → deploy_linux.sh 直接部署
```

> **首次使用 git pull 前**：如果服务器目录是用 `upload_to_oracle.bat`（scp）上传的，它不是 git 仓库，`git pull` 会报 `not a git repository`。先执行一次转换（账本、竞价文件、`.env`、`logs` 已被 gitignore，会原样保留；服务器上改过的 `config/config.yaml` 会被覆盖，可从备份找回）：
> ```bash
> cp -r ~/a_share_quant ~/a_share_quant.bak
> cd ~/a_share_quant
> git init
> git remote add origin https://github.com/ganggang0511-pixel/a_share_quant.git
> git fetch origin
> git checkout -f -B main origin/main
> ```

**Docker 部署**：代码在构建镜像时打包进容器，只 `git pull` 不会生效，必须重新构建：
```bash
cd ~/a_share_quant
git pull
docker compose up -d --build
```
`src/data`、`logs`、`config` 以目录方式挂载进容器，重新构建不会丢失账本和日志。

**deploy_linux.sh 部署**：宿主机 cron 每次直接调用仓库代码，`git pull` 后即生效：
```bash
cd ~/a_share_quant
git pull
# 若本次更新改了 requirements.txt，需要重新安装依赖：
source .venv/bin/activate && pip install -r requirements.txt
```

> ⚠️ **两种方式只保留一种。** 如果两条检查命令都有输出，说明容器内 cron 和宿主机 cron 同时在跑，每天的任务会执行两遍，账本会出现重复行。

---

## 🔒 API 安全与微服务配置

### 1. 环境变量配置 (`.env`)
```bash
API_HOST=127.0.0.1       # 默认监听本地回环，避免未鉴权直接暴露公网
API_PORT=8000
API_SECRET_KEY=your_token_here   # 若配置则启用 X-API-Key / Bearer 鉴权
```

### 2. API 核心端点
- `GET /api/snipe`：获取今日 09:25 集合竞价决断排名；
- `GET /api/pool/latest`：获取最新候选股票池数据；
- `GET /api/trade/ledger`：查看历史向前纸面交易结算账本（胜率、收益率）；
- `GET /api/stock/{code}`：实时分析单只股票分笔订单流与 POC 筹码（标注盘中实时/全天收盘切片）；
- `POST /api/screen`：异步触发盘后选股任务（受 Token 鉴权保护）。

---

## 📊 纸面交易结算账本示例 (`src/data/trade/paper_trading_ledger.csv`)

节选部分列，完整列还包括买入价来源、T+1 开盘价、开盘卖出收益、日内最大浮盈/浮亏等：

```
交易日期,卖出日期,代码,名称,竞价得分,T日开盘价,买入价(VWAP),T+1收盘卖出价,扣费净收益率%,可成交状态,胜负,日线来源
20261012,20261013,300917,特发服务,100,33.75,32.2534,31.63,-2.18,可成交,亏损,分钟线/分钟线
20261012,20261013,688222,成都先导,100,41.89,40.9917,38.36,-6.67,可成交,亏损,分钟线/东财
20261012,20261013,600059,古越龙山,100,11.73,11.3173,10.33,-8.97,可成交,亏损,分钟线/分钟线
20261012,20261013,301087,可孚医疗,75,59.34,59.2654,56.0,-5.76,可成交,亏损,东财/东财
20261012,20261013,002614,奥佳华,75,8.41,8.5117,8.04,-5.79,可成交,亏损,东财/分钟线
...
```
> **提示**：建议至少累积 60~120 个有效交易日样本后，再对策略参数进行统计检验与实盘决策。

## 📈 跟踪看板与原始数据存档

### 原始数据存档（`src/data/raw/`，不进 git）
免费接口拿不到历史竞价快照，新浪 1 分钟线也只保留最近约 8 个交易日，所以每天都要存一份：
- `raw/auction/tx_auction_{YYYYMMDD}.json.gz`：09:25 腾讯竞价快照原文（含每次轮询）+ 解析结果，sniper 运行时自动保存
- `raw/minute/sina_1min_{YYYYMMDD}.csv.gz`：当天相关标的（今日/昨日竞价候选 + 新池子）的新浪 1 分钟线原始数据，cron 16:20 保存

```bash
python run_all.py archive            # 存今天（非交易日自动跳过）
python run_all.py archive 20261013   # 存指定交易日
python run_all.py archive backfill   # 补存最近 7 个交易日（首次部署后立刻跑一次）
```

### 跟踪看板（`src/data/report/dashboard.html`）
每天 16:00 tracker 结算后自动刷新，也可手动 `python run_all.py report`。单文件 HTML，不依赖 CDN，下载到本地用浏览器打开：

```bash
scp -P <端口> <用户>@<服务器>:~/a_share_quant/src/data/report/dashboard.html .
```

内容：按 T 日汇总的胜率/等权平均净收益、账面收益（含 T+1 一字跌停无法卖出）、与中证1000 同期对比、复利累计净值与最大回撤、竞价得分分档（看收益是否随得分单调递增）、因子 IC、告警（竞价快照无效、跳过比例 > 20%、有竞价文件却没结算）。
样本不足 30 个交易日时，看板会提示结论不可靠。

## 网页操作面板（/panel）

在浏览器里操作整套系统：一键执行选股、竞价打分、T+1 结算、原始数据存档、刷新看板，执行时实时看日志；查看观察池、竞价结果、纸面账本、每日统计、跟踪看板和定时任务日志。

- **必须设置 `API_SECRET_KEY`。** 面板能执行任务，未设置密钥时 `/api/panel/*` 一律返回 503。`deploy_linux.sh` 会在 `.env` 为空时自动生成一个，用 `grep API_SECRET_KEY .env` 查看；Docker 部署请自己在 `.env` 里填好再 `docker compose up -d --build`。
- **只监听本机 `127.0.0.1:8000`，不对公网开放。** 在自己电脑执行 `ssh -L 8000:127.0.0.1:8000 用户名@服务器`，保持窗口不关，打开 `http://127.0.0.1:8000/panel`，输入密钥。
- **同一时间只跑一个任务。** 检测到 cron 触发的 `run_all.py` 正在运行时，手动执行会被拒绝，避免账本重复写入。
- 手动执行的日志保存在 `logs/panel_jobs/`，关掉网页任务也会继续跑，回来可以接着看。
- 非 Docker 部署：`deploy_linux.sh` 会注册 systemd 服务 `asq-api`（开机自启、崩溃自动重启），`sudo systemctl status asq-api` 查看状态。
- `deploy_linux.sh` 不再放行 8000 端口，并会删除旧版本脚本加过的 ufw / iptables 放行规则。

### 从外网访问面板：Cloudflare 固定隧道（推荐）

服务器不用开放任何端口，`cloudflared` 只向外连接 Cloudflare，自带 HTTPS。Docker 部署和非 Docker 部署都适用，因为两种方式都把面板监听在服务器本机 `127.0.0.1:8000`。

**前提：** 你有一个托管在 Cloudflare 上的域名。

1. **新建隧道。** Cloudflare 后台 → Zero Trust → Networks → Tunnels → Create a tunnel → 选 Cloudflared，名字随意，例如 `asq-panel`。
   按页面提示，在服务器上安装 cloudflared，并执行它给出的命令：
   ```bash
   sudo cloudflared service install <页面上给出的 token>
   ```
   回到后台，隧道状态变成 **Healthy** 就说明连上了。
2. **添加 Public Hostname。** 在隧道的 Public Hostname 页签里添加：
   - Subdomain：`panel`，Domain：你的域名
   - Service：Type 选 `HTTP`，URL 填 `127.0.0.1:8000`
3. **加访问控制（必须做，不要跳过）。** Zero Trust → Access → Applications → Add an application → Self-hosted：
   - Application domain：`panel.你的域名`
   - Policy：Action 选 `Allow`，Include 选 `Emails`，只填你自己的邮箱
   - 登录方式用默认的 One-time PIN（邮箱验证码）即可

   面板可以直接执行任务，放到公网上不能只靠 API Key 保护。
4. **访问。** 打开 `https://panel.你的域名/panel`，先用邮箱验证码通过 Cloudflare 登录，再在面板里输入 `API_SECRET_KEY`。

**排查与关闭：**
- `sudo systemctl status cloudflared` 查看隧道服务；`sudo journalctl -u cloudflared -n 50` 看日志。
- 后台显示 502：通常是面板服务没起来。非 Docker 部署看 `sudo systemctl status asq-api`，Docker 部署看 `docker ps`；在服务器上 `curl -i http://127.0.0.1:8000/readyz` 应返回 204。
- 临时关闭外网访问：`sudo systemctl stop cloudflared`，或在后台删掉这个 Public Hostname。

**不建议直接用 `IP:端口` 访问：** 走 HTTP 明文，API Key 会在网上明文传输；需要把服务改成监听 `0.0.0.0` 并在甲骨文安全列表放行端口；而且服务器 IP 已出现在本仓库的 git 历史里。用隧道就不需要在甲骨文安全列表放行 8000。
