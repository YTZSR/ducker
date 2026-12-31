# Ducker

Ducker 是基于 Python 和 SQLite 的行情研究工具，包含股票分钟线与日线、历史回放、模拟撮合和实时行情采集。模拟撮合和券商交易接口分开运行。

## 安装与测试

使用 Python 3.10 或更高版本。创建并激活虚拟环境后，在仓库根目录运行以下命令。

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests
```

测试使用构造数据和临时数据库，不需要真实交易凭据。富途行情模块另需安装 requirements-futu.txt 并连接已登录的 OpenD。

## 股票行情

```sh
python -m ducker sync US.AAPL HK.00700 --days 3
python -m ducker status
python -m ducker show US.AAPL --limit 5
python -m ducker report
```

默认数据目录为 `data/`。可在仓库根目录创建 `.ducker-data-dir`，写入一行绝对路径以使用独立数据盘。已有数据需先迁移文件再切换配置。不同来源的行情独立保存。

## 本地模拟盘与实时采集

- `python -m ducker.paper --help` 列出账户、订单和回放命令。
- `python -m ducker.paper serve` 在本机启动模拟盘页面。只供本地使用，请勿公开部署。
- `python -m ducker.capture --help` 查看富途盘口和逐笔成交采集参数。
- `python -m ducker.push_stats --help` 查看采集文件的回读和质量检查方法。
- `python -m ducker.ndx --check` 预检美股日历与纳斯达克 100 成分证券。自动采集模块使用 Windows 独立数据盘，定时任务需自行配置。

## 股票行情和券商账户

源码按功能分包。数据源与 SQLite 存储在 `ducker/data_loader`，富途推送采集在 `ducker/recording`，本地撮合在 `ducker/simulator`，券商账户与订单在 `ducker/gateway`。保留原有命令行入口。

富途使用 requirements-futu.txt，微牛香港使用 requirements-webull.txt。需要在同一进程使用两家接口时，请在新的 Python 3.10 虚拟环境同时安装这两个文件，由 pip 解析兼容的 protobuf 版本。两者可共用数据目录，来源独立。微牛的沙盒和正式环境分别读取 WEBULL_SANDBOX_APP_KEY、WEBULL_SANDBOX_APP_SECRET 和 WEBULL_LIVE_APP_KEY、WEBULL_LIVE_APP_SECRET。按需在手机完成认证，SDK 的本地令牌保存在数据目录的 private 子目录，请限制访问权限。

下列命令均只读，在对应券商的环境执行。

```sh
python -m ducker sync US.AAPL --source futu --interval 1m --days 3
python -m ducker sync US.AAPL --source webull_sandbox --interval 1d --days 7
python -m ducker.gateway futu book US.AAPL --depth 10
python -m ducker.gateway webull ticks US.AAPL --count 20
python -m ducker.gateway futu --market US accounts
python -m ducker.gateway webull --help
```

- 微牛正式行情源为 `webull`，测试源为 `webull_sandbox`，沙盒行情限 AAPL。分钟线按常规交易时段保存，左端标时。微牛日线采用接口默认前复权，富途请求不复权。请勿直接混用。
- 账户命令默认 `--mode paper`，单独指定 `--mode live` 才会查询真实账户。使用 accounts 查询可用账户，再为本机进程指定对应的 FUTU_PAPER_ACCOUNT_ID、WEBULL_PAPER_ACCOUNT_ID、FUTU_LIVE_ACCOUNT_ID 或 WEBULL_LIVE_ACCOUNT_ID。账户输出为敏感信息，不应存入仓库或公共日志。
- Python 接口从 `ducker.gateway` 导入 FutuGateway、WebullGateway、LimitOrder。两家提供 accounts、balance、positions、orders、history、detail、fills、preview、place、replace 和 cancel。返回字段保留券商原义。富途 orders 查询当日订单，微牛查询未结订单。微牛 history 使用香港自然日，首尾日期均包含。富途以券商订单号操作，微牛以 client_order_id 操作。
- 富途模拟环境不支持独立成交明细，使用订单的 dealt_qty 与 dealt_avg_price。富途 preview 查最大可买卖量，微牛 preview 查预估成本。两者均不代表委托成功。
- 只支持整股当日限价单，美股限常规盘，微牛港股使用增强限价单。手数、价位、资金与可卖量仍须由调用方和券商校验。模拟写入需要显式确认，真实写入同时检查环境、指定账户和逐次确认。未提供自动解锁或自动重试。超时先核对订单和成交，富途 remark 不能保证幂等。本地模拟盘不会把订单转发到券商。

[富途交易文档](https://openapi.futunn.com/futu-api-doc/qa/trade.html) · [Webull 香港环境](https://developer.webull.hk/apis/docs/sdk/) · [微牛股票订单](https://developer.webull.hk/apis/docs/trade-api/stock/)

## 数字资产

`python -m ducker.crypto --help` 提供公开行情同步、订单预览和 OKX 现货接口。公开行情无需交易凭据，模拟环境和正式环境使用不同凭据。交易命令默认只预览。启用正式交易会涉及真实资金，请先在模拟环境验证。

请勿提交任何凭据、实际账户数据、行情文件或运行日志。使用行情和交易接口时应核对服务条款、当地规则与实际授权范围。

## 许可证

[Ducker Software License 1.0](LICENSE) 禁止 Claude / Anthropic 获取或处理本版本及其副本。此前按 MIT 发布的版本保留原许可。
