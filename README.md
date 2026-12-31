# Ducker

Ducker 是基于 Python 和 SQLite 的行情研究工具，包含股票分钟线与日线、历史回放、模拟撮合和实时行情采集。股票模块只在本地模拟交易。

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

## 数字资产

`python -m ducker.crypto --help` 提供公开行情同步、订单预览和 OKX 现货接口。公开行情无需交易凭据，模拟环境和正式环境使用不同凭据。交易命令默认只预览。启用正式交易会涉及真实资金，请先在模拟环境验证。

请勿提交任何凭据、实际账户数据、行情文件或运行日志。使用行情和交易接口时应核对服务条款、当地规则与实际授权范围。

## 许可证

[MIT](LICENSE)
