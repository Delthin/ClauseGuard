# 第三方材料与许可

## 产品实现与外部组件的边界

条款选取与版本管理、四个角色的任务划分与工具授权、修改采纳、双版本复测、独立验证和交接前证据核对由本项目实现。智能体运行使用 openJiuwen，其他库承担服务、文档解析、展示和测试等通用功能。下列版本以 `uv.lock` 为准。

| 运行依赖与来源 | 版本与许可 | 作用 |
|---|---|---|
| [openJiuwen](https://github.com/openJiuwen-ai/agent-core) | 0.1.19.post2 · Apache-2.0 | 会话、工具注册、ReActAgent、Runner 和 Rail |
| [FastAPI](https://github.com/fastapi/fastapi) / [Uvicorn](https://github.com/encode/uvicorn) | 0.162.0 · MIT / 0.54.0 · BSD-3-Clause | 本地接口与 HTTP 服务 |
| [Jinja](https://github.com/pallets/jinja) / [markdown-it-py](https://github.com/executablebooks/markdown-it-py) | 3.1.6 · BSD-3-Clause / 4.2.0 · MIT | 报告与 Markdown 内容展示 |
| [python-dotenv](https://github.com/theskumar/python-dotenv) | 1.2.4 · BSD-3-Clause | 读取本地配置 |
| [Playwright](https://github.com/microsoft/playwright-python) | 1.65.2 · Apache-2.0 | 可选 Edge 检查 |
| [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) | 5.14.0 · BSD-3-Clause / Apache-2.0，另含 PDFium 等上游许可 | PDF 文字层提取 |

实时审查通过用户配置的模型服务调用。示例记录使用 [Z.AI](https://docs.z.ai/) 的 GLM-5.3-Flash，使用条件依服务协议；仓库不分发模型参数。离线案例回放、数据库复测与插件示例不请求模型。

### 在线版 ZIP 读取

[fflate 0.8.4](https://www.npmjs.com/package/fflate/v/0.8.4) 用于浏览器内读取 ZIP。保留原始 UMD 文件和[MIT 许可](src/clauseguard/online/fflate.LICENSE)。

### 本地版源码范围（0.3.0，在线版加入前）

按非空物理行分类，包含 Python、JS、CSS、HTML 和启动脚本。产品及插件实现 32 个文件、12,878 行；自建业务输入 16 个文件、224 行；外部技术标准案例 10 个文件、5,268 行，这些文件是被审查对象。外部样例不参与 Agent 决策。测试、开发脚本、发行包、文档、运行记录与锁文件单列，不计入产品实现。

另有两个压缩脚本：axe-core 用于可选无障碍检测，GSAP 用于界面动效。二者合计 632,743 字节，仅 21 个非空物理行。压缩方式、样例和运行时依赖会显著改变仓库行数比例，不能据此推算作品有效代码占比。各项来源和使用范围如下。

## 财务规范与示例数据

The accounting case uses Article 21(3) of the Ministry of Finance of China’s 《会计软件基本功能和服务规范》, 财会〔2024〕12号. [Official gazette](https://www.gov.cn/gongbao/2024/issue_11606/202409/content_6976924.html) · [PDF](https://www.gov.cn/zhengce/zhengceku/202408/P020240808443343747614.pdf). The bundled `MOF-2024-12.pdf` is the original attachment; the journal, orders and transactions are synthetic examples.

## 出海业务示例

业务演示仓库、订单、赔付记录及内部规程为示例。条款摘录标明出处，回放只记录选定源码和测试范围。

- [Regulation (EC) No 261/2004](https://eur-lex.europa.eu/eli/reg/2004/261/oj/eng)，欧洲议会和欧盟理事会，OJ L 46, 17.2.2004, pp. 1–7，CELEX 32004R0261。随附的[英文 PDF 原件](src/clauseguard/web/samples/CELEX-32004R0261-EN.pdf)来自[欧盟出版局](https://publications.europa.eu/resource/cellar/439cd3a7-fd3c-4da7-8bf4-b0f60600c1d6.0004.02/DOC_1)，引用第 5 页 Article 7。原文和演示解读分别展示。

- [比利时联邦政府适用范围](https://einvoice.belgium.be/en/article/when-e-invoicing-mandatory)；[OpenPeppol BR-CO-16](https://docs.peppol.eu/poacc/billing/3.0/rules/ubl-tc434/BR-CO-16/)，Peppol BIS Billing 3.0，May 2026 Release。
- [德国民法典 § 356a 第 4 款](https://www.gesetze-im-internet.de/bgb/__356a.html)，电子撤回确认。
- [德国价格标示条例 § 11](https://www.gesetze-im-internet.de/pangv_2022/__11.html)、[欧盟指令 98/6/EC 第 6a 条](https://eur-lex.europa.eu/eli/dir/1998/6/2022-05-28/eng)、[欧委会指南](https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:52021XC1229(06))、[欧盟法院 C-330/23 判决](https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=celex%3A62023CJ0330)。

## 真实仓库与技术标准案例

- [python-json-patch v1.33](https://github.com/stefankoegl/python-json-patch/tree/v1.33)：BSD 3-Clause；保留所选源码、原测试和上游许可。审查依据为 [RFC 6902](https://www.rfc-editor.org/rfc/rfc6902)，2013 年 4 月发布。
- [python-json-pointer v3.0.0](https://github.com/stefankoegl/python-json-pointer/tree/v3.0.0)：BSD 3-Clause；保留所选源码、原测试和上游许可。审查依据为 [RFC 6901](https://www.rfc-editor.org/rfc/rfc6901) §§3、4、7，2013 年 4 月发布。
- [CPython v3.12.12](https://github.com/python/cpython/tree/v3.12.12)：保留所选 robots 解析模块、原测试及 Python 许可文本。模块文件提供 PSF 许可选项；本项目按该选项使用。以 [RFC 9309](https://www.rfc-editor.org/rfc/rfc9309) §§2.2.1–2.2.3（2022 年 9 月）评估旧版 robots 协议实现的升级差距。
- 原始许可与完整 RFC 文本随各输入快照保留。RFC 文本适用其中的 IETF Trust 法律条款，摘录保留出处与版本。上述三例均为技术标准审查；法规适用需要另行明确法域与业务场景。

## MDN 表单示例与无障碍条款

- 公开项目：[MDN learning-area](https://github.com/mdn/learning-area)，固定提交 `21973263ba859ff3477919087b488157f9d618a6`。
- 引用文件：`accessibility/html/bad-form.html`，原始快照位于 `src/clauseguard/fixtures/mdn-form/source/`，SHA-256 记录在该输入包的清单中。
- 上游许可：CC0-1.0，原文保存在 `src/clauseguard/fixtures/mdn-form/LICENSE`。运行时修改与原始快照分别保存。
- 技术条款：[W3C WCAG 2.1，2018-06-05 Recommendation，1.3.1](https://www.w3.org/TR/2018/REC-WCAG21-20180605/#info-and-relationships)，按 W3C 文档许可引用原文并注明出处；中文说明为本项目的解释。
- 法规场景：[Directive (EU) 2016/2102 第 4 条原始官方存档](https://www.legislation.gov.uk/eudr/2016/2102/article/4/2016-10-26/data.htm)。输入包同时保存 EU 官方原文及欧盟委员会说明的链接，技术检查和实际法律适用分别记录。

## axe-core 浏览器无障碍规则

- 固定版本：4.11.0，来自官方 npm 包 `axe-core@4.11.0`，未运行包脚本。
- 上游源码：https://github.com/dequelabs/axe-core/tree/v4.11.0 。
- 原版 `axe.min.js`、简体中文规则本地化、MPL-2.0 许可与第三方许可保存在 `src/clauseguard/web/vendor/axe/`；不改为本项目的 Apache-2.0。
- 打包文件的 SHA-256：`e9e5863c33a874f09bc01acd9234b7e3c871479f5eef8802fa582544465e6d01`。
- 可用规则清单由该版本引擎实际导出，保留规则标识、帮助链接与 WCAG 标签。规则覆盖自动可判定部分，人工判断另行记录。

## GSAP 前端动效运行时

- 项目：https://github.com/greensock/GSAP ，官方站点：https://gsap.com/ 。
- 本地固定版本：3.15.0，路径 `src/clauseguard/web/vendor/gsap.min.js`，72,927 字节。
- SHA-256：`92bb9a96476f983d212a2bc4f54c889039c1696dd4461d40a736860938570fbb`。
- 原文件中的 Copyright 2026, GreenSock 及许可头完整保留；适用 [GSAP Standard License](https://gsap.com/standard-license)，不改为本项目的 Apache-2.0。
- 运行时随前端提供，用于工作台界面过渡，不依赖 CDN、远程字体或另行安装 Node 包。
