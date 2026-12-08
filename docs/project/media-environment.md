# 媒体解析与工具依赖

Python、Node 和原生服务安装统一见[开发环境配置](development-setup.md)。Python 媒体依赖锁为 `workbench/media-requirements.lock`，覆盖 DOCX、XLSX、PPTX、Pillow 和 PDFium 等解析组件；`scripts/lock_media.sh` 使用基础锁约束重建。系统 OCR 与 LibreOffice 属于独立外部依赖，安装 Python 包不会自动提供它们。

| 格式/工具 | 行为与依赖 |
| --- | --- |
| PDF | 保留文字层；含图片/矢量内容的页面生成原页渲染资产；页尺寸、旋转与渲染尺寸分别记录 |
| 图片/扫描页 | CPU OCR 需 `tesseract` 和语言 traineddata（如 eng、chi_sim）；缺失或识别失败保留资产和 warning，并返回 partial/failed |
| DOCX | 按正文、内嵌图与表格顺序解析，表格内图片保留；使用原生段落/元素/单元格定位，不编造页码 |
| XLSX | 保留工作表、单元格地址、合并范围、隐藏状态和单位；公式只读取保存值，不执行公式；缺缓存为 unknown/partial |
| PPTX | 保存原图与幻灯片定位；复杂内容用独立 LibreOffice profile 转 PDF，再由 PDFium 渲染；不支持内容明确 partial |
| `read_image` | 使用独立 `WORKBENCH_VISION_*` 配置，发送经过授权检查的图片/区域内容；视觉观察与原件分开记录 |
| `query_table` | 确定性白名单运算，记录筛选/参与单元格与单位；不能计算未知公式值或混合单位 |

摄取视觉替代由 `WORKBENCH_INGESTION_VISION=true` 显式启用，默认关闭。它与问答时按需 `read_image` 是不同调用路径，均需要实际视觉服务；已配置不等于识别质量通过。

主要媒体配置：`WORKBENCH_OCR_COMMAND`、`WORKBENCH_OCR_LANGUAGE`、`WORKBENCH_MEDIA_RENDER_SCALE`（默认 1.5）、`WORKBENCH_MEDIA_TIMEOUT_SECONDS`（30）、`WORKBENCH_MEDIA_MAX_PIXELS`（40000000）、`WORKBENCH_MEDIA_MAX_PAGES`（300）。渲染/OCR 使用独立子进程与超时，只管理本次创建的进程，禁 GPU 并限制 CPU 线程。

解析器、渲染/OCR 配置、OCR 二进制 hash、视觉模型配置与 prompt 版本进入缓存身份。仅完整解析缓存；复用时重新绑定当前版本资产。KB-local BuildArtifact 中的图像字节属于内部缓存，不进入公开日志；删除资料使对应缓存失效。

`WORKBENCH_INGESTION_MAX_MODEL_CALLS` 默认 4，按同一 job 跨 Worker/Provider 重试累计实际 HTTP 尝试；429/连接重试计数，未知结果不盲目重发。图片字节单列，不当作普通文本 token；供应商未返回 usage 时保持未知。`GET /api/jobs/{id}` 返回脱敏模型计量。

当前验证范围见[验证记录](validation.md)。
