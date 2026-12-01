# jdreport

本地、离线的京东店铺数据分析。把你从商家后台导出的文件——订单明细、售后明细、流量日报——
交给它，得到一份可复现的**事实包**（`bundle/`）和一份只讲事实的 HTML 报告。

- **不联网、不上传、不经过任何服务器。** 全部在你自己的机器上跑。
- **产物里没有个人信息。** 客户姓名 / 地址 / 电话在读取时就被丢掉，写盘前再扫一遍。
- **事实和判断分开。** `facts.json` 只有数字；报告只渲染这些数字，并把需要判断的段落
  单独标出来，让读者一眼看出哪些是算出来的、哪些是推断的。
- **可复现。** 同样的输入 + 同样的 profile ⇒ 同样的 `facts_hash`。测试数据就在仓库里，
  重新生成是逐字节一致的。

## 进度

| 阶段 | 状态 |
| --- | --- |
| 骨架、平台 profile、测试数据生成器 | 完成 |
| ingest → mapping → clean → checks → metrics（CLI，出 `facts.json`） | 完成（M1） |
| bundle（`facts.json`、`manifest.json`、`qa_flags.md`、`run.log`） | 完成（M1） |
| 图表、中英双语 HTML 报告、简报、Excel 附录、zip | 完成（M2） |
| 本地界面（只绑 127.0.0.1） | 完成（M3） |
| `doctor`、内置字体、便携包、CI | 完成（M4） |

M1 是无界面阶段：CLI 跑出事实包，七条恒等式在测试数据上成立。M2 加上读者要看的产物——
15 张图、每种语言一份 HTML 报告、Markdown 简报、Excel 附录，以及一个把它们装起来的 zip；
它们全部只从 `facts.json` 渲染，所以报告不可能和你手里的数字对不上。报告只写事实：
第 08 章和第 10 章是 `data-judge` 占位，故意留空（D-26）。M3 是本地界面：五屏，走的
是同一条管线，不联网、不需要构建。M4 是发布就绪：`doctor`、自带中文字体、便携 zip、CI。

## 本地界面

界面是双语的：页头有 **语言 / Language:**，切换后整页（以及它写出的报告）都用那种
语言；词典覆盖页面上每一个标签、提示、影响句和错误。勾选"同时生成英文报告"会多写一份
另一种语言的报告（D-41）。

## 本地界面

```bash
.venv/Scripts/jdreport serve --port 8765
```

启动时会打印 `数据不会离开这台电脑 · data never leaves this machine`，只绑 `127.0.0.1`——
即使你显式要求绑别的地址也会被拒绝；每个请求都必须带本机的 `Host` 头（DNS rebinding
在这里不是漏洞）。五屏走的就是 CLI 的同一条管线：

1. **选择文件** — 把导出文件放进各自的槽位，看系统认出它是什么（格式、编码、是否加密）、
   从文件名推断的期间，以及两份文件共同包含的那一天。密码只在这一次会话、只在内存里。
2. **字段映射** — 每个字段匹配到哪一列、置信度、用的表头行；个人信息列标红并丢弃；
   20 行预览先让你看一眼解析出来的「机型 / 品牌」再决定要不要信。对不上的列可以手动指。
3. **数据体检** — 九条发现，每条带等级和**实测**影响（「不处理会多算 GMV 21,034.51 元」）。
   其中两条由你决定保留还是修复；`block` 级（个人信息）必须确认之后「开始分析」才会解锁。
4. **运行** — 管线自己报当前阶段；取消会在下一个阶段边界停下，不会写半个包。
5. **结果** — 报告放在同源 iframe 里，左边是目录，下面是下载栏，还有一条说明丢掉了哪些列。

界面是 `http.server` + Jinja2，不是 NiceGUI（D-34）：便携包里少冻四个库，而且服务端
小到可以在运行之前读完。

## 检查这台机器

```bash
jdreport doctor          # 中文，一项一行
jdreport doctor --json   # 同样的事实，给便携包和 CI 用
```

十二项检查：Python 版本、依赖、平台 profile、图表字体、`127.0.0.1:8765` 是否被占用、
临时目录是否可写、当前路径对 Windows 是否过长、控制台编码、促销日历需要的时区数据。
只有**失败**才会返回 1；缺中文字体只是警告，并会直说图表里的中文会变成方框。

## 下载（不用装 Python）

到 [最新 Release](https://github.com/x6a2/jdreport/releases/latest) 下载 zip，解压到**除
`C:\Program Files` 之外的任意目录**，双击 `启动.bat`。包里自带 CPython 3.12，打开本机
界面（127.0.0.1），全程不联网。

从源码构建：

```bash
python tools/build_portable.py          # dist/jdreport-portable-win64/ + .zip
```

产物是一个文件夹：`启动.bat` 打开界面、`命令行.bat` 走命令行，里面是一份真的 CPython 3.12。
不用安装，压缩后约 70 MB。脚本会先**运行**一遍构建结果（`version`、`doctor --json`、用夹具
跑一次 analyze）再写 zip（D-39）。这个 zip 只挂在 Release 上，不入库——它有 70 MB，而 GitHub
单文件超过 100 MB 会被拒。

## 拿测试数据跑一遍

测试数据是加密的（它是测试数据，密码只写在测试里）：

```bash
export JDREPORT_PASSWORD=fixture-pass-2026      # Windows: set JDREPORT_PASSWORD=...
.venv/Scripts/jdreport analyze \
  --sales tests/fixtures/sales_2026-09-24_2026-10-24.xlsx \
  --sales tests/fixtures/sales_2026-10-24_2026-11-23.xlsx \
  --aftersales tests/fixtures/aftersales_2026-09-24_2026-10-24.xlsx \
  --aftersales tests/fixtures/aftersales_2026-10-24_2026-11-13.xlsx \
  --traffic tests/fixtures/traffic_2026-10-24_2026-11-23.csv \
  --period "P1=2026-09-24:2026-10-23" --period "P2=2026-10-24:2026-11-23" \
  --locale all \
  --out out/m1
```

输出先是每期一行、体检统计、恒等式统计、`charts 15`、报告文件名，然后 `out/m1/` 里是：

| 文件 | 是什么 |
| --- | --- |
| `facts.json` | 只有数字，每个比率都带分母 |
| `manifest.json` | 来源文件、表头行、哈希、映射、检查结果、恒等式 |
| `qa_flags.md` | 触发了哪些坑，以及影响量 |
| `brief.md` | 一页纸的 Markdown 摘要 |
| `appendix.xlsx` | 报告里的表逐张铺成 sheet，可复现 |
| `report.zh-CN.html` / `report.en-US.html` | 报告本体，除 `charts/` 外自包含 |
| `charts/*.png` | 15 张图，P1 灰、P2 蓝 |
| `run.log` | 跑了什么、什么顺序、用了多久 |

以及装着它们的 `out/m1.zip`。HTML 直接用浏览器打开即可，不需要起服务。
`--locale zh-CN`（默认）或 `--locale en-US` 只出一份，`--locale all` 出两份；
只想要数字时用 `--no-report`，跳过图表、报告、简报、附录和 zip。

退出码：`0` 正常 · `1` 恒等式不成立或有 `reject` 级发现 · `2` 输入不可用。
`--disable <check-id>` 临时关掉一条检查（变异测试用它）；`--dry-run` 只算不写包。

## 测试

```bash
.venv/Scripts/python -m pytest -q
```

- `test_regression.py` — 跑出的 facts 必须和 `tests/fixtures/expected_facts.json`
  一致（浮点相对误差 1e-6），包必须可复现，且不含个人信息。
- `test_invariants.py` — 七类恒等式逐条成立；外加合成数据上的分摊精确到分。
- `test_mutations.py` — 每条检查关掉之后，只有那一条发现消失，其它数字一个都不变。
- `test_ui.py` — 起一个真的服务器：会话、上传、解锁、映射、体检、确认、运行、预览。
- `test_report.py` — 两种语言都渲染、15 张图都在、没有 `None`/`NaN`。
- `test_doctor.py` — 内置字体真的能画出中文；路径过长会失败。

`tools/check_repo.py` 是仓库红线：不提交数据文件、不出现真实品牌名、不出现手机号/身份证号。

## 测试数据

`tests/fixtures/` 里是一个虚构的小世界（两个虚构品牌 `Lumen` 和 `Halcyon`，约 1.7k 单；
所有姓名、地址、电话都是明显假的），故意埋了 [docs/TRAPS.md](docs/TRAPS.md) 里写的八个坑。

```bash
python tools/make_fixture.py            # 重新生成（确定性，种子固定）
python tools/make_fixture.py --verify-only
```

重新生成是确定性的：同一个种子 ⇒ 同样的字节 ⇒ `tests/fixtures/fixture_manifest.json`
里同样的 sha256。如果某个依赖改变了字节，manifest 测试会失败，让这个变化被看见，而不是
被悄悄吸收。

## 目录

```
src/jdreport/       管线各层（ingest, mapping, clean, checks, metrics, bundle, render, ui）
src/jdreport/platforms/jd.yaml   京东导出 profile：列名别名、状态词表、大促日历
tools/              测试数据、golden、便携包、仓库红线
docs/               DECISIONS / TRAPS / SCHEMA
tests/              测试数据 + 回归、变异、恒等式、界面、报告、doctor 测试
examples/bundle/    一份完整产出的示例（虚构数据）
```

## 隐私

这个仓库里**没有任何真实店铺数据**。`data/`、`out/`、`profiles/`、`bundle/` 都在
`.gitignore` 里；测试数据由固定种子生成，品牌是虚构的。加密的那份测试文件，密码只写在
测试代码里，且从不写到磁盘或日志。

真实品牌名唯一出现的地方是 `tools/make_fixture.py` 的拒绝清单——它存在正是为了拒绝生成
这些名字；`privacy.no_real_brand` 会拿生成出来的行去比对。

## 许可

Apache-2.0，见 [LICENSE](LICENSE)。

`docs/` 下的文档和报告模板（`src/jdreport/render/templates/`）采用 CC BY-NC 4.0：
可以阅读、分享、在非商业用途下改编，需署名。内置字体子集采用 SIL Open Font License 1.1，
见 [src/jdreport/assets/fonts/OFL.txt](src/jdreport/assets/fonts/OFL.txt)。
