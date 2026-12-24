from __future__ import annotations

from pathlib import Path

import pytest

from domain.knowledge.chunking import (
    _normalize_text,
    extract_document_units,
    extract_xlsx_units,
    split_text,
    validate_upload_bytes,
)


def test_split_text_boundaries_and_chinese_punctuation() -> None:
    assert split_text("") == []
    assert split_text("   \n\t  ") == []

    with pytest.raises(ValueError):
        split_text("abc", chunk_size=30, chunk_overlap=0)
    with pytest.raises(ValueError):
        split_text("abc", chunk_size=60, chunk_overlap=60)

    # 超长无标点字符串：不死循环且每块长度不超过 chunk_size
    long_unbroken = "A" * 260
    unbroken_chunks = split_text(long_unbroken, chunk_size=100, chunk_overlap=20)
    assert len(unbroken_chunks) >= 3
    assert all(len(c) <= 100 for c in unbroken_chunks)

    # 中文规则段落优先按句末标点切分并保留重叠
    rules = "。" .join(
        [
            f"运营规则第{i}条：净成交GMV按支付完成口径统计，需剔除取消订单与已确认退款金额"
            for i in range(1, 10)
        ]
    ) + "。"
    chunks = split_text(rules, chunk_size=150, chunk_overlap=30)
    assert len(chunks) >= 2
    assert all(c.strip() for c in chunks)
    # 相邻块包含一定重叠上下文
    assert chunks[0][-15:] in chunks[1] or chunks[0][-8:] in chunks[1]


def test_markdown_table_repeats_header_on_every_chunk() -> None:
    rows = "\n".join(
        f"| 指标{i} | 净成交口径定义说明第{i}项（需扣除退款与测试订单） | T+1 日终 |"
        for i in range(1, 18)
    )
    md = f"# 运营指标口径表\n\n| 指标名称 | 定义说明 | 更新频率 |\n| --- | --- | --- |\n{rows}\n"
    tmp = Path(__file__).parent / "_tmp_md_table_check.md"
    try:
        tmp.write_text(md, encoding="utf-8")
        units = extract_document_units(tmp, "ops_table.md", chunk_size=260, chunk_overlap=40)
        assert len(units) >= 2
        for unit in units:
            assert "| 指标名称 | 定义说明 | 更新频率 |" in unit.content
            assert "| --- | --- | --- |" in unit.content
            assert unit.metadata.get("kind") == "markdown_table"
    finally:
        if tmp.exists():
            tmp.unlink()


def test_extract_xlsx_units_repeats_headers_and_skips_blank_rows(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "指标口径"
    ws.append(["指标", "统计公式", "复核阈值"])
    ws.append([None, None, None])  # 空行应跳过
    for i in range(1, 8):
        ws.append([f"指标{i}", f"分子{i}/分母{i}", f">{i * 1000}元需人审"])

    ws2 = wb.create_sheet("售后规则")
    ws2.append(["场景", "规则"])
    ws2.append(["退款", "支付后7天内原路退回"])

    xlsx_path = tmp_path / "ops_glossary.xlsx"
    wb.save(xlsx_path)

    units = extract_xlsx_units(xlsx_path, filename="ops_glossary.xlsx", max_rows_per_chunk=3)
    sheet1_units = [u for u in units if u.metadata.get("sheet") == "指标口径"]
    sheet2_units = [u for u in units if u.metadata.get("sheet") == "售后规则"]

    assert len(sheet1_units) == 3  # 7 rows / 3 per chunk => 3 chunks
    assert len(sheet2_units) == 1
    for unit in sheet1_units:
        assert "表头：指标 | 统计公式 | 复核阈值" in unit.content
        assert "工作表：指标口径" in unit.content
    assert "退款" in sheet2_units[0].content


def test_extract_docx_and_validate_upload_bytes(tmp_path: Path) -> None:
    docx_mod = pytest.importorskip("docx")
    doc = docx_mod.Document()
    doc.add_paragraph("大额异常订单复核规范：单笔退款超过 5000 元必须人工审批。")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "等级"
    table.cell(0, 1).text = "阈值"
    table.cell(1, 0).text = "高危"
    table.cell(1, 1).text = "5000元"
    docx_path = tmp_path / "rules.docx"
    doc.save(docx_path)

    units = extract_document_units(docx_path, "rules.docx")
    combined = "\n".join(u.content for u in units)
    assert "5000 元" in combined
    assert "| 等级 | 阈值 |" in combined

    # 文件魔数与白名单校验
    safe_name, ext = validate_upload_bytes("../etc/rules.md", b"# title\nhello", max_bytes=1024)
    assert safe_name == "rules.md" and ext == ".md"
    with pytest.raises(ValueError, match="UNSUPPORTED_FILE_TYPE"):
        validate_upload_bytes("bad.exe", b"MZ...", max_bytes=1024)
    with pytest.raises(ValueError, match="UNSUPPORTED_FILE_TYPE"):
        validate_upload_bytes("fake.pdf", b"not a pdf", max_bytes=1024)
    with pytest.raises(ValueError, match="UNSUPPORTED_FILE_TYPE"):
        validate_upload_bytes("bin.txt", b"abc\x00def", max_bytes=1024)
    with pytest.raises(OverflowError, match="KB_FILE_TOO_LARGE"):
        validate_upload_bytes("big.txt", b"x" * 2048, max_bytes=1024)


def test_split_text_single_sentence_overlap_no_double_echo_and_reflow() -> None:
    # 模拟 PDF 自动折行导致的句中换行，以及编号步骤列表保留换行
    text = (
        "您可以通过查看操作日志，了解您的账号在EIP产品内的访问和使用行为，便于对历史操作进行分析和回\n"
        "溯。\n"
        "1. 登录EIP管理控制台。\n"
        "2. 在顶部菜单栏处，选择EIP的地域。\n"
        "3. 在弹性公网IP页面，找到目标EIP，单击EIP实例ID。\n"
        + "\n".join(
            f"{i}. 规则说明第{i}条：需要完整保留句末标点与换行结构，确保语义连贯并支持精确检索。"
            for i in range(4, 18)
        )
    )
    chunks = split_text(text, chunk_size=260, chunk_overlap=80)
    assert len(chunks) >= 3
    assert "分析和回溯。" in chunks[0]
    assert "。\n2. 在顶部菜单栏处" in chunks[0]
    assert all(len(c) <= 260 for c in chunks)

    # 相邻切片重叠应从完整句/行开始，且单个切片内部不得出现重复回声
    for prev_chunk, next_chunk in zip(chunks, chunks[1:], strict=False):
        assert "。" not in next_chunk[:1]
        assert next_chunk.startswith(("您可以通过", "1.", "2.", "3.")) or any(
            next_chunk.startswith(f"{i}. ") for i in range(4, 18)
        )
        assert prev_chunk != next_chunk
    for chunk in chunks:
        lines = [ln for ln in chunk.splitlines() if len(ln) >= 15]
        assert len(lines) == len(set(lines))


def test_normalize_text_fixes_pdf_radicals_and_keeps_fullwidth_punctuation() -> None:
    raw = "⽤户指南：查看操作⽇志，⽀持⽬标⻚⾯（⻔户/⻛险/⻅证）⼀次检索。"
    cleaned = _normalize_text(raw)
    assert cleaned == "用户指南：查看操作日志，支持目标页面（门户/风险/见证）一次检索。"


def test_extract_pdf_units_cross_page_section_strips_boilerplate_and_adds_breadcrumb(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pypdf = pytest.importorskip("pypdf")
    wm = "PLWEOHCXB7F4F255514DE67CAC0336B2EF83E3493A62D540B0E703005343103E101044531083E51F7310633310100473331093B7OIWEHQAE"
    long_body = "".join(
        f"第{i}条运维核查说明：请在变更窗口前完成弹性公网IP状态检查并记录操作日志编号。\n"
        for i in range(1, 14)
    )
    pages_text = [
        "目录\n5.1. 管理标签 1\n5.2. 查看操作日志 2\n弹性公网IP 用户指南·目录\n> 文档版本：20240724 I\n" + wm,
        "5.1. 管理标签\n" + long_body + "5.2. 查看操作日志\n弹性公网IP 用户指南·运维与监控\n> 文档版本：20240724 2\n" + wm,
        "操作步骤\n1. 登录EIP管理控制台。\n2. 在操作日志页签，查看操作日志。\n弹性公网IP 用户指南·运维与监控\n> 文档版本：20240724 3\n" + wm,
    ]

    class _FakePage:
        def __init__(self, content: str) -> None:
            self._content = content

        def extract_text(self, extraction_mode: str = "plain") -> str:
            _ = extraction_mode
            return self._content

    class _FakeReader:
        outline: list[object] = []

        def __init__(self, path_str: str) -> None:
            _ = path_str
            self.pages = [_FakePage(t) for t in pages_text]

    monkeypatch.setattr(pypdf, "PdfReader", _FakeReader)
    import importlib

    real_import = importlib.import_module

    def _hide_pymupdf(name: str, package: str | None = None) -> object:
        if name == "pymupdf4llm":
            raise ModuleNotFoundError("pymupdf4llm hidden for fallback test", name=name)
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", _hide_pymupdf)
    pdf_path = tmp_path / "manual.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")

    units = extract_document_units(pdf_path, "manual.pdf", chunk_size=320, chunk_overlap=80)
    sec_51 = [u for u in units if u.metadata.get("section") == "5.1. 管理标签"]
    sec_52 = [u for u in units if u.metadata.get("section") == "5.2. 查看操作日志"]

    assert len(sec_51) >= 2
    assert sec_51[1].content.startswith("[5.1. 管理标签]\n")
    assert all(wm not in u.content for u in units)
    assert all("文档版本：20240724" not in u.content for u in units)

    # 5.2 标题（第2页末尾）与正文（第3页开头）应合并到同一切片，且不混入 5.1 内容
    assert len(sec_52) == 1
    assert "5.2. 查看操作日志" in sec_52[0].content
    assert "1. 登录EIP管理控制台。" in sec_52[0].content
    assert "运维核查说明" not in sec_52[0].content
    assert sec_52[0].metadata["page_start"] == 2
    assert sec_52[0].metadata["page_end"] == 3
    assert "第2-3页" in sec_52[0].source


def test_markdown_strips_hr_keeps_blockquotes_and_binds_heading_intro_to_table(
    tmp_path: Path,
) -> None:
    md = (
        "# 运营制度样本\n\n"
        "> **生效日期**：2026-11-01\n"
        "> **适用范围**：全站渠道（自然流量、广告流量、活动流量、会员复购）\n"
        "> **版本状态**：正式生效\n\n"
        "---\n\n"
        "## 3. 运营规则与审批制度（HITL 红线）\n\n"
        "### 3.1 异常退款复核分级规则\n\n"
        "为防范资金风险与恶意套现，所有退款申请必须按金额分级流转：\n\n"
        "| 退款类型 | 处理方式 | 审批角色 |\n"
        "| :--- | :--- | :--- |\n"
        "| 小额 `<= 500 元` | 自动放行 | 无需审批 |\n"
        "| 大额 `> 5000 元` | 升级双审 | 运营主管 + 财务负责人 |\n\n"
        "***\n\n"
        "### 3.2 示例脚本\n\n"
        "```yaml\n"
        "---\n"
        "key: value\n"
        "```\n\n"
        "---\n\n"
        "## 5. 近期运营事件台账\n\n"
        "> **说明**：以下事件用于归因分析。\n\n"
        "### 事件 E-01：弹窗切换\n"
        "- **影响渠道**：活动流量\n"
    )
    md_path = tmp_path / "ops_rules.md"
    md_path.write_text(md, encoding="utf-8")

    units = extract_document_units(md_path, "ops_rules.md", chunk_size=512, chunk_overlap=120)
    assert all(u.content.strip() not in {"---", "***", "___"} for u in units)
    assert all(len(u.content.strip()) >= 10 for u in units)

    # blockquote 多行不得粘连成一行
    assert "> **适用范围**：全站渠道（自然流量、广告流量、活动流量、会员复购）\n> **版本状态**：正式生效" in units[0].content
    assert "---" not in units[0].content

    # 3.1 标题 + 引导句 + 表格合并到同一切片，且保留父标题 HITL 红线
    table_units = [u for u in units if u.metadata.get("kind") == "markdown_table"]
    assert len(table_units) == 1
    assert "## 3. 运营规则与审批制度（HITL 红线）" in table_units[0].content
    assert "### 3.1 异常退款复核分级规则" in table_units[0].content
    assert "为防范资金风险与恶意套现，所有退款申请必须按金额分级流转：" in table_units[0].content
    assert "| 小额 `<= 500 元` | 自动放行 | 无需审批 |" in table_units[0].content
    assert "3. 运营规则与审批制度（HITL 红线） > 3.1 异常退款复核分级规则" in table_units[0].source

    # 代码块内部的 YAML 分隔线 `---` 应原样保留
    code_unit = next(u for u in units if "key: value" in u.content)
    assert "```yaml\n---\nkey: value\n```" in code_unit.content

    # 第 5 节极短引言应合并入紧随其后的事件 E-01
    event_unit = next(u for u in units if "事件 E-01" in u.content)
    assert "5. 近期运营事件台账" in event_unit.content
    assert "以下事件用于归因分析" in event_unit.content


def test_split_text_drops_symbol_only_merges_short_and_carries_dangling_lead() -> None:
    assert split_text("---\n\n***\n\n。") == []
    assert split_text("短规则说明") == ["短规则说明"]

    # 末尾孤立的短标签/标题应随下一块一起切出，不被留在上一块末尾
    prefix = "。".join(
        f"第{i}条免责声明说明：请用户在使用服务前认真阅读平台服务条款与风险提示内容"
        for i in range(1, 5)
    ) + "。"
    body = "适用于可能会产生风险的场景。建议在业务低峰期执行变更操作，或提前完成数据备份，并保留审批单号以便审计核查。"
    text = f"{prefix}\n\n通用约定\n格式 说明 样例\n警告\n\n{body}"

    chunks = split_text(text, chunk_size=200, chunk_overlap=40)
    assert len(chunks) >= 2
    assert not chunks[0].rstrip().endswith("警告")
    assert "通用约定" not in chunks[0]
    assert any("通用约定" in c and "警告" in c and "适用于可能会产生风险的场景" in c for c in chunks)


def test_split_text_absorbs_short_fresh_tail_and_caps_overlap() -> None:
    # 前段接近 chunk_size，最后仅剩一句短尾：应并回上一片而不是生成高重复尾巴片
    sentences = [
        f"第{i}条规则说明：用于描述平台通用操作约定与格式示例内容。"
        for i in range(1, 15)
    ]
    tail = "{} 或者 {a|b} 表示必选项，至多选择一个。 switch {active|stand}"
    text = "\n\n".join(sentences) + f"\n\n{tail}"

    chunks = split_text(text, chunk_size=360, chunk_overlap=120)
    assert len(chunks) == 1 or len(chunks[-1]) > 150
    assert tail in chunks[-1]

    # 单句超过 overlap 上限时不触发 1.35x 放大
    long_items = [
        f"步骤{i}：在管理控制台中打开弹性公网IP列表页面并定位需要操作的实例记录，然后单击查看详细信息按钮继续确认状态与配置参数。"
        for i in range(1, 10)
    ]
    capped_chunks = split_text("\n".join(long_items), chunk_size=260, chunk_overlap=80)
    assert len(capped_chunks) >= 2
    for prev_chunk, next_chunk in zip(capped_chunks, capped_chunks[1:], strict=False):
        overlap = 0
        for k in range(min(len(prev_chunk), len(next_chunk), 200), 0, -1):
            if prev_chunk.endswith(next_chunk[:k]):
                overlap = k
                break
        assert overlap <= int(260 * 0.2)


def test_extract_pdf_units_with_pymupdf4llm_cleans_tables_and_pages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib
    import types

    fake_pages = [
        {
            "text": (
                "## 通⽤约定\n\n"
                "|**格式**|**说明**|**样例**|\n"
                "|---|---|---|\n"
                "|||**警告**|\n"
                "|**警告**|适⽤于可能会产⽣⻛险的场景。|重启操作将导致业务中断，建<br>议您在低峰期操作。|\n"
                "|斜体|表示参数。|bae log list --instanceid<br>Instance_ID|\n"
                "PLWEOHCXB7F4F255514DE67CAC0336B2EF83E3493A62D540B0E703005343103E101044531083E51F7310633310100\n"
            )
        },
        {
            "text": (
                "### **5.1. 管理标签**\n\n"
                "|**配置**|**说明**|\n"
                "|---|---|\n\n"
                "### **5.2. 查看操作日志**\n\n"
                "|**步骤**|**操作**|\n"
                "|---|---|\n"
                "|1|登录控制台。|\n\n"
                "6. **可选：** 单击 **操作详情** 查看记录。\n"
            )
        },
    ]

    fake_mod = types.SimpleNamespace(to_markdown=lambda *args, **kwargs: fake_pages)
    real_import = importlib.import_module

    def _inject_pymupdf(name: str, package: str | None = None) -> object:
        if name == "pymupdf4llm":
            return fake_mod
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", _inject_pymupdf)
    pdf_path = tmp_path / "cloud_manual.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")

    units = extract_document_units(pdf_path, "cloud_manual.pdf", chunk_size=512, chunk_overlap=120)
    assert all("PLWEOHCXB7F4F255514DE67CAC0336B2EF83E3493A62D540" not in u.content for u in units)
    assert all("<br>" not in u.content for u in units)

    # 第 1 页通用约定表：空首列拆分行合并、兼容部首修复、表头与表格完整保留
    conv = units[0]
    assert conv.metadata["kind"] == "markdown_table"
    assert conv.metadata["page_start"] == 1
    assert "第1页" in conv.source
    assert "|||" not in conv.content
    assert "**警告** 重启操作将导致业务中断，建议您在低峰期操作。" in conv.content
    assert "bae log list --instanceid Instance_ID" in conv.content

    # 第 2 页：残缺空表头（5.1）被剔除；5.2 标题解粗体并与表格及收尾短步骤合并
    assert all("5.1. 管理标签" not in u.content for u in units)
    log_unit = next(u for u in units if "5.2. 查看操作日志" in u.content)
    assert "### **5.2." not in log_unit.content
    assert "|1|登录控制台。|" in log_unit.content
    assert "6. **可选：** 单击 **操作详情** 查看记录。" in log_unit.content
    assert log_unit.metadata["page_start"] == 2



