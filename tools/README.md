# 工具代码

选股系统侧的机械脚本（脱敏公开版）：数据拉取、机械筛选、名单组装、
回测统计、邮件交付全部脚本化，模型只做判断与结论。
脚本按生产链路分目录，路径约定为 `~/workspace/` 下的本地数据层
（行情主档、快照、报告目录），部署时按自己环境调整。

## data/ 数据层

- `market_data.py` 共享行情数据层：基础信息表、快照、涨跌停池、
  除权日历、昨日成交额硬门、题材概念标签
- `trade_calendar.py` 交易日历（纯标准库，静态表）
- `snapshot_metronome.py` 盘中快照节拍器（定时落盘全市场快照）
- `snapshot_to_archive.py` 收盘快照归档进日K主档（带 15:00 时间闸）
- `update_archive_daily.py` 日K主档每日增量 + 除权锚点校对
- `verify_archive.py` 主档完整性扫描 + 活源抽查
- `data_keeper.py` / `local_store.py` / `safe_store.py` 本地数据维护
- `fetch_gateway.py` 取数网关（限流/重试收口）
- `sina_pull_lock.py` 新浪全市场拉取互斥锁（竞价/节拍器/滚动自拉排队，不叠加打源）
- `holder_pool.py` 全市场股东户数池（每晚维护、变更才更新，名单「股东」列数据源）
- `la4am_fetch.py` / `panqian_fetch.py` / `cuihua_fetch.py` / `jiyao_fetch.py`
  四家盘前研判零 token 抓取落盘

## auction/ 竞价链

- `auction_fetch.py` 09:25 竞价快照竞速抓取
- `auction_screen.py` 竞价机械筛选（涨幅/额/放量/温和榜）
- `auction_brief_kit.py` / `auction_brief_skeleton.py` /
  `auction_brief_finalize.py` 竞价简版：候选包 → 骨架稿 → 组装发送
- `auction_vol_screen.py` 竞价放量筛选器
- `auction_merge.py` 竞价四线名单合并（跨线零重合裁定）
- `auction_prep_local.py` 竞价预备池本地计算
- `surprise_finalize.py` 竞价超预期/深水低开/大面点名组装
- `surprise_refresh.py` 超预期盘中机械刷新

## intraday/ 盘中滚动

- `intraday_digest.py` 全市场快照压缩摘要（盘中盯盘取数）
- `intraday_buckets.py` 候选分桶（涨幅/量比/异动）
- `intraday_direction_pack.py` 盘中方向数据包
- `rolling_prep.py` / `rolling_skeleton.py` / `rolling_finalize.py`
  滚动选股：准备 → 骨架 → 组装发送（走强名单/多线提示在此生成）
- `multi_line_highlight.py` 多线正式名单重点提示
- `intraday_vol_screen.py` 盘中成交放量筛选器

## buypoint/ 买点型与尾盘

- `snapshot_picks.py` 买点型选股（突破/低吸/承接三型，快照逐拍判定）
- `vwap_reclaim_check.py` 黄线（VWAP）回收选股
- `agg_mail.py` 20 分钟合并窗发送 + 走强名单
- `agg_tail_flush.py` 合并窗尾触发补刷
- `tail_shadow_scan.py` 长上影线名单扫描（尾盘前置）
- `tail_prep.py` 尾盘数据准备
- `duiliang_pool.py` 堆量池（已暂停，代码保留）
- `shadow_morning_report.py` 触发位晨报（已停，代码保留）

## review/ 回测与记账

- `mention_collect.py` 提及注册表收集（首提为准，含竞价各段）
- `gen_mention_review.py` 提及回测报告生成（午间/收盘）
- `picks_day_ledger.py` / `ledger_finalize.py` 推荐记账
- `auction_backtest.py` 竞价回测
- `backtest_grid_surprise.py` 超预期参数网格回测
- `snapshot_picks_backtest.py` 买点型回测
- `buy_point_stats.py` 买点型统计
- `evolution_review.py` 每周进化复盘素材与记账（含逻辑线单独账）

## common/ 通用

- `table_fields.py` 名单表格标准字段计算
- `hard_filter_check.py` 共同硬门检查
- `market_fact_sheet.py` 市场事实表（涨停计数严格口径等）
- `breadth_daily.py` 市场宽度日频
- `emotion_series.py` 情绪序列
- `theme_cycle.py` 题材周期
- `event_calendar.py` 事件日历
- `new_stock_alert.py` 新股提示
- `delivery_watchdog.py` 交付看门狗

## delivery/ 交付

- `md_to_html_email.py` Markdown → HTML 邮件转换器（表格着色、
  股票链接、理由折叠、宽表不溢出）
- `send_report.py` / `send_raw.py` 邮件发送（大正文走 raw 通道）
- `send_guard.py` 发送防重守卫
- `screen_deliver.py` 筛选器结果交付

## 说明

- 邮箱地址等已脱敏为 example.com，部署时改成自己的。
- 研究线方法论只在 docs/ 做框架介绍；博主原文与付费内容不在仓内。
- 部分脚本依赖本地数据层目录结构，单独运行前先读文件头注释。

## logic/ 逻辑线

- `logic_packet.py` 投研投喂邮件去重打包（附件抽文本、限额截断）
- `logic_cards.py` 逻辑判定卡片整理
