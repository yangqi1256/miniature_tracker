# Mini A Ture 价格追踪 & 囤货推荐

盯着 miniature.com 的价格和库存，只看你要的尺码（默认 **3y/98cm**），自动记录价格历史，挑出值得买的好价，生成带图片和链接的报告，还能推送到手机。

## 30 秒上手

1. 电脑上装好 Python 3.8 或更高版本（Mac 一般自带，Windows 去 python.org 下载）
2. 把 `miniature_tracker.py`、`config.example.json` 放在同一个文件夹
3. 在这个文件夹里打开终端，运行：

```bash
python3 miniature_tracker.py
```

4. 打开生成的 `miniature_report.html` 就能看到推荐清单

> 第一次运行还没有价格历史，「历史新低」「降价」「补货」这些提醒要从第二次运行开始才有。建议每天跑 1–2 次。

## 自定义（推荐）

把 `config.example.json` 复制一份改名为 `config.json`，按需修改，然后运行：

```bash
python3 miniature_tracker.py --config config.json
```

| 字段 | 作用 | 例子 |
|---|---|---|
| `sizes` | 目标尺码，可多个（同时囤下一码） | `["3y/98cm", "4y/104cm"]` |
| `country` | 站点国家，影响价格 | `BE` 比利时、`FR` 法国、`DE` 德国、`NL` 荷兰 |
| `collections` | 扫描范围，`all`=全店；只想看 Outlet 用 `sale`（更快） | `["sale"]` |
| `min_discount_good` / `min_discount_great` | 「值得买 / 强烈推荐」的折扣线（%） | `30` / `50` |
| `target_prices` | 各品类心理价（€），低于它也会被推荐 | 连体衣 110、外套 75 … |
| `watchlist` | 一直盯着的款，名字里包含关键词即可 | `["matwisti", "matwilbo"]` |
| `exclude_keywords` | 不想看的款 | `["swim"]` |
| `include_size_ranges` | 帽子手套的 `2-4y`、`92-98cm` 这类区间码也算命中 | `true` |

临时改参数也可以直接用命令行，例如：

```bash
python3 miniature_tracker.py --sizes 3y/98cm,4y/104cm --collections sale
```

## 推荐规则

- 🔥 **强烈推荐**：折扣 ≥ 50%；或折扣 ≥ 30% 且（创历史新低 / 低于心理价的 8 折）
- 👍 **值得买**：折扣 ≥ 30%；或价格 ≤ 品类心理价
- 👀 **关注清单**：watchlist 里的款，没到好价也会列出来
- 卡片标签：⭐历史新低、📉降价、🔁补货、🆕新上架、⚠️断码中（同色只剩 ≤30% 尺码有货）、🧊反季囤、✅低于心理价
- 🛒 **凑单建议**：以最划算的一件为主，搭配出「刚好过 €70 包邮、花钱最少」的组合

折扣是相对官网划线价算的；如果没有划线价，就和脚本记录到的历史最高价比。

## 每日邮件日报

在 `config.json` 的 `email` 里填收件人。发件邮箱和密码建议用环境变量 `MAT_SMTP_USER`、`MAT_SMTP_PASS` 提供（Gmail 要用「应用专用密码」）。`send_daily: true` 每次运行都发，`false` 只有出现新好价或变化时才发。部署到 GitHub 的完整步骤见 `GitHub部署步骤.md`。

## 推送到手机（可选，任选一种）

在 `config.json` 的 `notify` 里填好就行。首次运行会推送当天前 8 个好价，之后**只推送有变化的**（新上架 / 降价 / 补货 / 历史新低），不会刷屏。

- **ntfy（最简单，免费免注册）**：手机装 ntfy App → 订阅一个别人猜不到的名字，比如 `mat-mama-8x7k2` → 填到 `ntfy_topic`
- **微信（Server酱）**：在 sct.ftqq.com 用微信登录拿 SendKey → 填到 `serverchan_key`
- **Telegram**：找 @BotFather 建 bot 拿 token，再拿自己的 chat_id → 填 `telegram_bot_token`、`telegram_chat_id`
- **其他**：`webhook_url` 会收到 JSON（title / text / items）

密钥也可以用环境变量代替写进文件：`MAT_NTFY_TOPIC`、`MAT_SERVERCHAN_KEY`、`MAT_TELEGRAM_TOKEN`、`MAT_TELEGRAM_CHAT`、`MAT_WEBHOOK_URL`。

## 每天自动运行

**Mac / Linux（cron）**：终端里 `crontab -e`，加一行（每天 9 点和 20 点）：

```
0 9,20 * * * cd /你的/文件夹 && /usr/bin/python3 miniature_tracker.py --config config.json >> tracker.log 2>&1
```

**Windows（任务计划程序）**：创建基本任务 → 每天 → 操作选「启动程序」，程序填 `python`，参数填 `miniature_tracker.py --config config.json`，「起始于」填脚本所在文件夹。

**没有常开的电脑？用 GitHub Actions（免费）**：新建一个**私有**仓库，放入脚本和 `config.json`，在仓库 Settings → Secrets 里加 `MAT_NTFY_TOPIC` 等，然后新建 `.github/workflows/track.yml`：

```yaml
name: miniature-tracker
on:
  schedule: [{cron: "0 7,18 * * *"}]   # UTC 时间，对应布鲁塞尔冬令时 8 点和 19 点
  workflow_dispatch:
jobs:
  run:
    runs-on: ubuntu-latest
    permissions: {contents: write}
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: {python-version: "3.12"}
      - run: python miniature_tracker.py --config config.json
        env:
          MAT_NTFY_TOPIC: ${{ secrets.MAT_NTFY_TOPIC }}
      - run: |
          git config user.name tracker-bot
          git config user.email tracker-bot@users.noreply.github.com
          git add miniature_prices.db miniature_report.html miniature_report.csv
          git commit -m "update prices" || true
          git push
```

（数据库会提交回仓库，这样价格历史不会丢。）

## 注意

- 数据来自 miniature.com 公开的商品数据（Shopify `products.json`），最终价格以结算页为准
- 「历史最低」只统计脚本开始运行以后的记录，跑得越久越准
- Outlet 页面写明可能下单后仍缺货、不发货也不扣款——好价看到了就早点下单
- 包邮门槛 €70，退货手续费 €6.95，只发欧盟
- 请保持礼貌：每天跑 1–3 次足够，别改成每分钟
- 离线测试：`python3 miniature_tracker.py --from-json 保存的products.json --out-dir test`
