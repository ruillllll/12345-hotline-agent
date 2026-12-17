"""为 12345 热线部门知识库准备模拟文档、审核单、反馈与初始 Skill。

请仅在独立演示库运行 python -m scripts.seed_demo_data。所有示例均为合成数据。
脚本会合并旧部门记录、跳过已有文档和审核单、重置模拟反馈并写入初始 Skill。
模拟材料用于演练问答与审核流程，不作为正式政策或实际办理依据。
"""
from __future__ import annotations

import asyncio
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.deps import build_container


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# 沿用既有迁移标识，只合并旧部门 ID，不迁移政务服务部门的文件。
MIGRATE_MAP = {
    "dept_hqc": "dept_hqaq",
}
DELETE_DEPTS = ["dept_hqc"]


# 每组审核题依据当前生效的模拟文档编写，另保留一份待审文档和一份草稿。
DEPT_DATA: list[dict[str, Any]] = [
    {
        "dept_id": "dept_jwc",
        "skill": {
            "name": "政务服务办件进度查询",
            "keywords": ["政务服务", "办件", "进度", "编号", "受理", "查询", "补正", "回执"],
            "unique_rules": [
                "先区分咨询记录和正式办件，再说明对应的查询入口。",
                "解释办理状态时引用当前事项的进度说明，不承诺办结日期。",
            ],
        },
        "docs": [
            {
                "title": "【模拟】办件进度查询指南",
                "status": "active",
                "content": (
                    "# 【模拟】办件进度查询指南\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 查询办件进度时，先在受理回执上找到办件编号。\n\n"
                    "第二条 在示例平台进入“我的办件”，输入办件编号查看办理状态。\n\n"
                    "第三条 状态为“待补正”时，打开补正通知核对缺少的材料。"
                ),
            },
            {
                "title": "【模拟】办件补正材料提交说明",
                "status": "review",
                "content": (
                    "# 【模拟】办件补正材料提交说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 从办件详情打开补正通知。\n\n"
                    "第二条 按照通知中的材料清单上传对应文件。\n\n"
                    "第三条 提交后核对回执中的办件编号。"
                ),
            },
            {
                "title": "【模拟】窗口预约变更说明",
                "status": "draft",
                "content": (
                    "# 【模拟】窗口预约变更说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 进入预约记录，选中需要调整的预约。\n\n"
                    "第二条 在可选时段中重新选择办理时间。\n\n"
                    "第三条 确认变更后查看新的预约凭证。"
                ),
            },
        ],
        "badcases": [
            {"query": "办件编号在哪里找？", "bad_answer": "用来电号码就行。", "signal": "correction",
             "rule": "区分办件编号与来电号码。"},
            {"query": "办件进度从哪里查询？", "bad_answer": "去预约记录里找。", "signal": "down",
             "rule": "说明查询办件与预约变更的不同入口。"},
            {"query": "办件显示待补正，下一步做什么？", "bad_answer": "已经办结了。", "signal": "correction",
             "rule": "准确解释待补正状态和补正通知的用途。"},
        ],
        "review_qa": [
            {"question": "办件编号在哪里找？", "expected": "受理回执",
             "answer": "【模拟】查询办件进度时，先在受理回执上找到办件编号。"},
            {"question": "办件进度从哪里查询？", "expected": "我的办件",
             "answer": "【模拟】在示例平台进入“我的办件”，输入办件编号查看办理状态。"},
            {"question": "办件显示待补正，下一步做什么？", "expected": "打开补正通知",
             "answer": "【模拟】状态为“待补正”时，打开补正通知核对缺少的材料。"},
        ],
    },
    {
        "dept_id": "dept_xsc",
        "skill": {
            "name": "民政服务与养老助餐咨询",
            "keywords": ["民政", "养老", "助餐", "站点", "预约", "送餐", "就餐", "助餐点"],
            "unique_rules": [
                "核对服务站点及公示范围，避免将单一站点的安排推广至全部站点。",
                "区分到店用餐与送餐服务，费用和资格以对应来源为准。",
            ],
        },
        "docs": [
            {
                "title": "【模拟】养老助餐站点查询说明",
                "status": "active",
                "content": (
                    "# 【模拟】养老助餐站点查询说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 在示例服务地图选择所在街道，再筛选“养老助餐”。\n\n"
                    "第二条 站点详情页列出服务地址、开放时段和预约方式。\n\n"
                    "第三条 需要送餐时，先核对该站点公示的送餐范围。"
                ),
            },
            {
                "title": "【模拟】助餐预约登记说明",
                "status": "review",
                "content": (
                    "# 【模拟】助餐预约登记说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 在站点详情页选择预约日期。\n\n"
                    "第二条 核对就餐地点和用餐时段。\n\n"
                    "第三条 登记完成后查看预约记录。"
                ),
            },
            {
                "title": "【模拟】助餐服务意见反馈说明",
                "status": "draft",
                "content": (
                    "# 【模拟】助餐服务意见反馈说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 选择提供服务的站点。\n\n"
                    "第二条 补充服务日期与遇到的问题。\n\n"
                    "第三条 提交后可在反馈记录中查看处理进度。"
                ),
            },
        ],
        "badcases": [
            {"query": "怎么找附近的养老助餐点？", "bad_answer": "只有一个固定站点。", "signal": "down",
             "rule": "给出服务地图和街道筛选步骤。"},
            {"query": "助餐点几点开放？", "bad_answer": "所有站点全天开放。", "signal": "correction",
             "rule": "开放时段应按站点查询。"},
            {"query": "助餐点能送到家吗？", "bad_answer": "肯定能送。", "signal": "correction",
             "rule": "先核实站点公示范围，再判断能否送达。"},
        ],
        "review_qa": [
            {"question": "怎么找附近的养老助餐点？", "expected": "选择所在街道",
             "answer": "【模拟】在示例服务地图选择所在街道，再筛选“养老助餐”。"},
            {"question": "助餐点几点开放？", "expected": "站点详情页",
             "answer": "【模拟】站点详情页列出服务地址、开放时段和预约方式。"},
            {"question": "助餐点能送到家吗？", "expected": "送餐范围",
             "answer": "【模拟】需要送餐时，先核对该站点公示的送餐范围。"},
        ],
    },
    {
        "dept_id": "dept_cwc",
        "skill": {
            "name": "财政电子票据查询",
            "keywords": ["财政", "电子票据", "缴费", "票据", "查验", "退费", "凭证", "记录"],
            "unique_rules": [
                "先确认咨询的是财政票据还是缴费凭证，再提供相应查询方式。",
                "查验失败需核对票据信息，不根据单次失败判断真伪。",
            ],
        },
        "docs": [
            {
                "title": "【模拟】财政电子票据查验指南",
                "status": "active",
                "content": (
                    "# 【模拟】财政电子票据查验指南\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 在示例缴费记录中打开对应事项的电子票据。\n\n"
                    "第二条 进入票据查验页，核对票据代码和票据号码。\n\n"
                    "第三条 如查验信息不一致，先向开票单位核实。"
                ),
            },
            {
                "title": "【模拟】电子票据下载说明",
                "status": "review",
                "content": (
                    "# 【模拟】电子票据下载说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 从缴费记录打开电子票据。\n\n"
                    "第二条 选择下载并保存票据文件。\n\n"
                    "第三条 核对文件中的开票单位和缴费项目。"
                ),
            },
            {
                "title": "【模拟】重复缴费核对说明",
                "status": "draft",
                "content": (
                    "# 【模拟】重复缴费核对说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 分别查看两笔缴费记录。\n\n"
                    "第二条 比对缴费项目、订单编号和支付状态。\n\n"
                    "第三条 向收款单位提交核查请求并保留回执。"
                ),
            },
        ],
        "badcases": [
            {"query": "电子票据在哪里找？", "bad_answer": "到预约记录里找。", "signal": "down",
             "rule": "定位到具体缴费事项的票据入口。"},
            {"query": "查验票据要核对什么？", "bad_answer": "只要金额。", "signal": "correction",
             "rule": "列全查验信息。"},
            {"query": "查验结果不一致，找谁核实？", "bad_answer": "一定是假票。", "signal": "correction",
             "rule": "先建议向开票单位核实，避免武断判断。"},
        ],
        "review_qa": [
            {"question": "电子票据在哪里找？", "expected": "缴费记录",
             "answer": "【模拟】在示例缴费记录中打开对应事项的电子票据。"},
            {"question": "查验票据要核对什么？", "expected": "票据代码和票据号码",
             "answer": "【模拟】进入票据查验页，核对票据代码和票据号码。"},
            {"question": "查验结果不一致，找谁核实？", "expected": "开票单位",
             "answer": "【模拟】如查验信息不一致，先向开票单位核实。"},
        ],
    },
    {
        "dept_id": "dept_rsc",
        "skill": {
            "name": "人社服务与社保卡进度查询",
            "keywords": ["人社", "社保", "社保卡", "制卡", "领卡", "网点", "进度", "补换卡", "社会保障卡"],
            "unique_rules": [
                "区分制卡、领卡和补换卡流程。",
                "仅在来源明确时说明领卡地点与材料，保护持卡人隐私。",
            ],
        },
        "docs": [
            {
                "title": "【模拟】社会保障卡办理进度指南",
                "status": "active",
                "content": (
                    "# 【模拟】社会保障卡办理进度指南\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 在示例人社服务页选择“社保卡进度查询”。\n\n"
                    "第二条 状态为“制卡中”时，可在进度详情中查看最新记录。\n\n"
                    "第三条 状态为“待领取”时，按领卡通知核对领取网点和所需材料。"
                ),
            },
            {
                "title": "【模拟】社保卡网点查询说明",
                "status": "review",
                "content": (
                    "# 【模拟】社保卡网点查询说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 在网点地图中选择所在区域。\n\n"
                    "第二条 筛选需要办理的服务类型。\n\n"
                    "第三条 查看网点地址和对外服务时间。"
                ),
            },
            {
                "title": "【模拟】社保卡补换申请说明",
                "status": "draft",
                "content": (
                    "# 【模拟】社保卡补换申请说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 打开社保卡补换服务入口。\n\n"
                    "第二条 选择补换原因并核对申请信息。\n\n"
                    "第三条 提交后保存申请记录。"
                ),
            },
        ],
        "badcases": [
            {"query": "怎么查社保卡办理进度？", "bad_answer": "只能去柜台。", "signal": "down",
             "rule": "依据指南说明进度查询入口。"},
            {"query": "社保卡还在制卡中，在哪里看最新记录？", "bad_answer": "现在就能领了。", "signal": "correction",
             "rule": "区分制卡中与待领取的含义。"},
            {"query": "社保卡待领取，要核对哪些信息？", "bad_answer": "随便选个网点就行。", "signal": "correction",
             "rule": "提醒按领卡通知核对网点和材料。"},
        ],
        "review_qa": [
            {"question": "怎么查社保卡办理进度？", "expected": "社保卡进度查询",
             "answer": "【模拟】在示例人社服务页选择“社保卡进度查询”。"},
            {"question": "社保卡还在制卡中，在哪里看最新记录？", "expected": "进度详情",
             "answer": "【模拟】状态为“制卡中”时，可在进度详情中查看最新记录。"},
            {"question": "社保卡待领取，要核对哪些信息？", "expected": "领取网点和所需材料",
             "answer": "【模拟】状态为“待领取”时，按领卡通知核对领取网点和所需材料。"},
        ],
    },
    {
        "dept_id": "dept_yjsy",
        "skill": {
            "name": "住房保障申请与轮候查询",
            "keywords": ["住房保障", "公租房", "轮候", "保障房", "申请", "租赁住房", "房源", "配租", "登记"],
            "unique_rules": [
                "区分申请受理、轮候和配租状态。",
                "未找到配租通知时，不推断入住时间或房源安排。",
            ],
        },
        "docs": [
            {
                "title": "【模拟】公共租赁住房轮候查询说明",
                "status": "active",
                "content": (
                    "# 【模拟】公共租赁住房轮候查询说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 在示例住房保障服务页打开“轮候查询”。\n\n"
                    "第二条 选择申请批次，查看对应的轮候记录。\n\n"
                    "第三条 轮候记录仅反映当前排队状态，配租安排另见配租通知。"
                ),
            },
            {
                "title": "【模拟】公租房申请记录查询说明",
                "status": "review",
                "content": (
                    "# 【模拟】公租房申请记录查询说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 打开住房保障服务页中的申请记录。\n\n"
                    "第二条 按申请批次查找对应事项。\n\n"
                    "第三条 进入申请详情查看受理信息。"
                ),
            },
            {
                "title": "【模拟】配租通知查阅说明",
                "status": "draft",
                "content": (
                    "# 【模拟】配租通知查阅说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 在通知列表选择对应配租批次。\n\n"
                    "第二条 核对通知中的适用对象。\n\n"
                    "第三条 查看本批次办理地点及时间安排。"
                ),
            },
        ],
        "badcases": [
            {"query": "公租房轮候在哪里查询？", "bad_answer": "去缴费平台找。", "signal": "correction",
             "rule": "提供住房保障服务的查询入口。"},
            {"query": "提交过多次申请，怎么找到对应轮候记录？", "bad_answer": "只看最新一条。", "signal": "correction",
             "rule": "先按申请批次定位记录。"},
            {"query": "有轮候记录就能确定入住时间吗？", "bad_answer": "下个月就能入住。", "signal": "down",
             "rule": "轮候记录无法证明具体配租时间。"},
        ],
        "review_qa": [
            {"question": "公租房轮候在哪里查询？", "expected": "轮候查询",
             "answer": "【模拟】在示例住房保障服务页打开“轮候查询”。"},
            {"question": "提交过多次申请，怎么找到对应轮候记录？", "expected": "选择申请批次",
             "answer": "【模拟】选择申请批次，查看对应的轮候记录。"},
            {"question": "有轮候记录就能确定入住时间吗？", "expected": "配租通知",
             "answer": "【模拟】轮候记录仅反映当前排队状态，配租安排另见配租通知。"},
        ],
    },
    {
        "dept_id": "dept_zfxy",
        "skill": {
            "name": "市场监管与消费投诉登记",
            "keywords": ["市场监管", "消费投诉", "商家", "消费者", "交易", "订单", "争议", "诉求", "凭证"],
            "unique_rules": [
                "区分消费投诉和一般咨询，按诉求记录交易事实。",
                "登记前提醒来电人遮盖与投诉无关的个人信息。",
            ],
        },
        "docs": [
            {
                "title": "【模拟】消费投诉登记说明",
                "status": "active",
                "content": (
                    "# 【模拟】消费投诉登记说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 登记消费投诉时，先记录商家名称和交易时间。\n\n"
                    "第二条 描述交易争议并说明希望解决的具体问题。\n\n"
                    "第三条 提供交易凭证前，遮盖与投诉无关的个人信息。"
                ),
            },
            {
                "title": "【模拟】消费投诉补充凭证说明",
                "status": "review",
                "content": (
                    "# 【模拟】消费投诉补充凭证说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 查找原投诉记录。\n\n"
                    "第二条 选择与争议直接相关的交易凭证。\n\n"
                    "第三条 核对凭证与订单的对应关系后提交。"
                ),
            },
            {
                "title": "【模拟】投诉进度查询说明",
                "status": "draft",
                "content": (
                    "# 【模拟】投诉进度查询说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 在示例服务页进入投诉记录。\n\n"
                    "第二条 使用登记编号查找记录。\n\n"
                    "第三条 查看最近一次处理反馈。"
                ),
            },
        ],
        "badcases": [
            {"query": "登记消费投诉先记录什么？", "bad_answer": "只说大概金额。", "signal": "down",
             "rule": "记录必要的商家和交易信息。"},
            {"query": "投诉时怎么描述诉求？", "bad_answer": "只要说不满意。", "signal": "correction",
             "rule": "分别描述交易争议与具体诉求。"},
            {"query": "提交交易凭证要注意什么？", "bad_answer": "发完整截图。", "signal": "correction",
             "rule": "提醒遮盖与争议无关的个人信息。"},
        ],
        "review_qa": [
            {"question": "登记消费投诉先记录什么？", "expected": "商家名称和交易时间",
             "answer": "【模拟】登记消费投诉时，先记录商家名称和交易时间。"},
            {"question": "投诉时怎么描述诉求？", "expected": "希望解决的具体问题",
             "answer": "【模拟】描述交易争议并说明希望解决的具体问题。"},
            {"question": "提交交易凭证要注意什么？", "expected": "遮盖与投诉无关的个人信息",
             "answer": "【模拟】提供交易凭证前，遮盖与投诉无关的个人信息。"},
        ],
    },
    {
        "dept_id": "dept_hqaq",
        "skill": {
            "name": "城市管理与市政设施报修",
            "keywords": ["城市管理", "市政", "路灯", "报修", "设施", "故障", "照明", "路段", "维修", "工单"],
            "unique_rules": [
                "区分市政设施和小区内部设施，核实权属后再建议转办。",
                "依据工单记录说明进展，避免承诺未经确认的维修时间。",
            ],
        },
        "docs": [
            {
                "title": "【模拟】市政路灯故障登记说明",
                "status": "active",
                "content": (
                    "# 【模拟】市政路灯故障登记说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 登记路灯故障时，记录道路名称和附近地标。\n\n"
                    "第二条 补充故障现象，例如单盏不亮或整段熄灯。\n\n"
                    "第三条 需要跟进时，凭报修工单编号查询处理记录。"
                ),
            },
            {
                "title": "【模拟】市政设施问题补充说明",
                "status": "review",
                "content": (
                    "# 【模拟】市政设施问题补充说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 找到已有报修工单。\n\n"
                    "第二条 核对故障地点。\n\n"
                    "第三条 将补充描述关联到原工单。"
                ),
            },
            {
                "title": "【模拟】市政设施维修回访说明",
                "status": "draft",
                "content": (
                    "# 【模拟】市政设施维修回访说明\n\n仅供热线问答演示，不作为实际办理依据。\n\n"
                    "第一条 核对报修事项和地点。\n\n"
                    "第二条 记录设施当前使用情况。\n\n"
                    "第三条 若问题仍存在，在回访记录中注明。"
                ),
            },
        ],
        "badcases": [
            {"query": "路灯报修时怎么说清地点？", "bad_answer": "只报所在城区。", "signal": "down",
             "rule": "完整记录道路名称和附近地标。"},
            {"query": "路灯故障应该怎么描述？", "bad_answer": "不用说明故障情况。", "signal": "correction",
             "rule": "描述故障现象和影响范围。"},
            {"query": "路灯报修后怎么跟进？", "bad_answer": "第二天肯定修好。", "signal": "correction",
             "rule": "提供处理记录查询凭据，不承诺维修时限。"},
        ],
        "review_qa": [
            {"question": "路灯报修时怎么说清地点？", "expected": "道路名称和附近地标",
             "answer": "【模拟】登记路灯故障时，记录道路名称和附近地标。"},
            {"question": "路灯故障应该怎么描述？", "expected": "单盏不亮或整段熄灯",
             "answer": "【模拟】补充故障现象，例如单盏不亮或整段熄灯。"},
            {"question": "路灯报修后怎么跟进？", "expected": "报修工单编号",
             "answer": "【模拟】需要跟进时，凭报修工单编号查询处理记录。"},
        ],
    },
]


# =====================================================================
async def migrate_departments(container) -> None:
    store = container.store
    for from_dept, to_dept in MIGRATE_MAP.items():
        moved = 0
        # documents
        for d in await store.list_documents(dept_id=from_dept):
            d["dept_id"] = to_dept
            await store.upsert("documents", d)
            moved += 1
        # chunks
        for c in await store.list_all_chunks(dept_id=from_dept):
            c["dept_id"] = to_dept
            await store.upsert("chunks", c)
        # doc_relations
        for r in await store.list_relations():
            changed = False
            if r.get("from_dept") == from_dept:
                r["from_dept"] = to_dept
                changed = True
            if r.get("to_dept") == from_dept:
                r["to_dept"] = to_dept
                changed = True
            if changed:
                await store.upsert("doc_relations", r)
        # review orders
        for o in await store.list_review_orders(dept_id=from_dept):
            o["dept_id"] = to_dept
            await store.upsert("review_orders", o)
        # test questions
        for q in await store.list_test_questions(dept_id=from_dept):
            q["dept_id"] = to_dept
            await store.upsert("test_questions", q)
        print(f"[迁移] {from_dept} -> {to_dept}: 文档 {moved} 份（含 chunks/关联/审核单/题库）")

    for dept_id in DELETE_DEPTS:
        if await store.get_department(dept_id) is not None:
            await store.delete("departments", dept_id)
            await store.delete("dept_memory", dept_id)
            print(f"[合并] 已删除冗余部门 {dept_id}")


async def seed_docs(container) -> None:
    store = container.store
    tmp_dir = Path(tempfile.mkdtemp(prefix="hotline_seed_"))
    try:
        for item in DEPT_DATA:
            dept_id = item["dept_id"]
            existing = {d.get("title") for d in await store.list_documents(dept_id=dept_id)}
            for spec in item["docs"]:
                title = spec["title"]
                if title in existing:
                    print(f"[跳过] 已存在 {dept_id}《{title}》")
                    continue
                fp = tmp_dir / f"{title}.md"
                fp.write_text(spec["content"], encoding="utf-8")
                try:
                    doc = await container.indexer.ingest(str(fp), dept_id=dept_id, uploaded_by="seed_demo")
                    # 设置不同状态 + 记录 pipeline 阶段
                    await store.update_document(doc["_id"], {
                        "status": spec["status"],
                        "pipeline_stages": [
                            {"key": "upload", "name": "上传", "done": True},
                            {"key": "parse", "name": "格式解析", "done": True},
                            {"key": "clean", "name": "清洗", "done": True},
                            {"key": "chunk", "name": "语义切片", "done": True, "detail": f"{doc.get('chunk_count', 0)} 切片"},
                            {"key": "metadata", "name": "元数据提取", "done": True, "detail": doc.get("doc_type", "other")},
                            {"key": "vectorize", "name": "向量化", "done": doc.get("vector_status") == "ready"},
                            {"key": "index", "name": "索引构建", "done": doc.get("vector_status") == "ready"},
                            {"key": "relations", "name": "跨部门关联挖掘", "done": True, "detail": "0 关联"},
                        ],
                    })
                    print(f"[文档] {dept_id}《{title}》(status={spec['status']}, {doc.get('chunk_count', 0)} chunks)")
                except Exception as exc:  # noqa: BLE001
                    print(f"[失败] {dept_id}《{title}》: {exc}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def seed_review_orders(container) -> None:
    store = container.store
    for item in DEPT_DATA:
        dept_id = item["dept_id"]
        order_id = f"review_{dept_id}_seed"
        if await store.get_review_order(order_id) is not None:
            print(f"[跳过] 审核单已存在 {order_id}")
            continue
        qa_pairs = [
            {
                "question": q["question"],
                "expected": q["expected"],
                "answer": q["answer"],
                "citations": [],
                "confidence": 0.8,
                "verdict": None,
                "correct": None,
                "correction": "",
            }
            for q in item["review_qa"]
        ]
        order = {
            "_id": order_id,
            "dept_id": dept_id,
            "doc_id": "",
            "doc_title": item["skill"]["name"] + "（模拟审核单）",
            "status": "pending",
            "qa_pairs": qa_pairs,
            "total": len(qa_pairs),
            "correct": 0,
            "accuracy": None,
            "created_at": _now(),
            "reviewed_at": None,
            "reviewed_by": None,
        }
        await store.insert_review_order(order)
        print(f"[审核单] {dept_id} 生成待审核单 {order_id} ({len(qa_pairs)} 题)")


async def seed_badcases_and_skills(container) -> None:
    store = container.store
    for item in DEPT_DATA:
        dept_id = item["dept_id"]
        skill_spec = item["skill"]

        # 1) badcase：写入 feedback + traces（供 Loop Reflect）
        #    演示 badcase 每次重跑都恢复为"未消费"，保证"手动触发 Loop"始终有反馈可观察
        for i, bc in enumerate(item["badcases"]):
            fb_id = f"fb_{dept_id}_{i}"
            await store.upsert("feedback", {
                "_id": fb_id,
                "session_id": "",
                "user_id": "student",
                "query": bc["query"],
                "answer": bc["bad_answer"],
                "kind": "explicit",
                "signal": bc["signal"],
                "detail": {"root_cause": "retrieval" if bc["signal"] == "down" else "generation", "rule": bc["rule"], "dept_id": dept_id},
                "consumed": False,
                "created_at": _now(),
            })
            trace_id = f"trace_{dept_id}_bad_{i}"
            if await store.get("traces", trace_id) is None:
                await store.upsert("traces", {
                    "_id": trace_id,
                    "session_id": "",
                    "user_id": "student",
                    "query": bc["query"],
                    "answer": bc["bad_answer"],
                    "intent": {"type": "regulation_consult", "depts": [dept_id]},
                    "verification": {"passed": False, "score": 0.4, "issues": [bc["rule"]]},
                    "latency_ms": 1200,
                    "success": False,
                    "created_at": _now(),
                })

        # 1.5) good case：正确回答的 👍 反馈（用于计算回答采纳率，标记已消费、不进入 Loop 队列）
        for g_i, gq in enumerate(item["review_qa"][:1]):
            await store.upsert("feedback", {
                "_id": f"fb_{dept_id}_up_{g_i}",
                "session_id": "",
                "user_id": "student",
                "query": gq["question"],
                "answer": gq["answer"],
                "kind": "explicit",
                "signal": "up",
                "detail": {},
                "consumed": True,
                "created_at": _now(),
            })

        # 2) 初始 skill：unique_rules（部门独特规则）+ rubric_rules（初始为空，运行 Loop 后由 Reflect 沉淀）
        skill_id = f"skill_{dept_id}_seed"
        skill = {
            "_id": skill_id,
            "name": skill_spec["name"],
            "dept_id": dept_id,
            "scope": "department",
            "trigger": {
                "intent_patterns": skill_spec["keywords"],
                "entities_required": ["matter"],
                "confidence_threshold": 0.75,
            },
            "action": {
                "type": "workflow",
                "steps": [
                    {"step": 1, "action": "extract_entity", "params": {"entity": "matter"}},
                    {"step": 2, "action": "retrieve", "params": {"query": "{matter} 相关政策", "top_k": 5}},
                    {"step": 3, "action": "generate", "params": {"template": "department"}},
                ],
            },
            "unique_rules": skill_spec["unique_rules"],
            "rubric_rules": [],
            "metrics": {"trigger_count": 0, "success_rate": 0.0, "avg_latency_ms": 0, "last_triggered": ""},
            "version": 1,
            "status": "active",
            "auto_generated": False,
            "created_by": "seed",
            "created_at": _now(),
        }
        await store.upsert_skill(skill)
        print(f"[badcase] {dept_id} 已准备 {len(item['badcases'])} 条未消费反馈 + {len(item['badcases'])} 条失败 trace + 1 条 👍 反馈")
        print(f"[Skill] {dept_id} 初始技能《{skill_spec['name']}》：{len(skill_spec['unique_rules'])} 条独特规则（rubric 规则运行 Loop 后沉淀）")


async def main() -> None:
    settings = get_settings()
    container = build_container(settings)
    if container.mongo is not None:
        await container.mongo.connect()
    if hasattr(container.session_store, "connect"):
        try:
            await container.session_store.connect()
        except Exception:
            pass

    print("== 1/4 合并历史部门并迁移关联记录 ==")
    await migrate_departments(container)

    print("\n== 2/4 每部门生成 3 份模拟文档（active/review/draft） ==")
    await seed_docs(container)

    print("\n== 3/4 每部门生成待审核单 ==")
    await seed_review_orders(container)

    print("\n== 4/4 生成模拟反馈与初始 Skill，供 Loop 后续复核 ==")
    await seed_badcases_and_skills(container)

    print("\n完成。")
    if container.mongo is not None:
        await container.mongo.close()


if __name__ == "__main__":
    asyncio.run(main())
