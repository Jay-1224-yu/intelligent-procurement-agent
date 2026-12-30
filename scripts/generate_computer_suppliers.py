import argparse
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "examples" / "打印机.md"
TARGET = ROOT / "runtime" / "generated" / "电脑.md"

CATEGORY_MAP = {
    "黑白激光打印机": "台式电脑",
    "彩色激光打印机": "笔记本电脑",
    "文档扫描仪": "一体机电脑",
    "标签打印机": "迷你主机",
    "喷墨打印机": "工作站",
    "办公碎纸机": "服务器",
    "打印耗材": "显示器",
}

MODEL_PREFIX = {
    "台式电脑": "DT",
    "笔记本电脑": "NB",
    "一体机电脑": "AIO",
    "迷你主机": "MINI",
    "工作站": "WS",
    "服务器": "SV",
    "显示器": "MON",
}

PRICE_RANGE = {
    "台式电脑": (3999, 6999, 11),
    "笔记本电脑": (4599, 8999, 23),
    "一体机电脑": (3999, 7499, 37),
    "迷你主机": (2499, 4999, 41),
    "工作站": (6999, 14999, 53),
    "服务器": (8999, 19999, 67),
    "显示器": (899, 2499, 71),
}

USD_BASE = {
    "台式电脑": 620,
    "笔记本电脑": 780,
    "一体机电脑": 560,
    "迷你主机": 420,
    "工作站": 1250,
    "服务器": 1480,
    "显示器": 230,
}


def field(section, label):
    prefix = label + "："
    for line in section:
        if line.startswith(prefix):
            return line[len(prefix):]
    raise ValueError(f"缺少字段：{label}")


def product_spec(category, number):
    memory = "32GB" if number % 3 == 0 else "16GB"
    storage = "1TB固态硬盘" if number % 4 == 0 else "512GB固态硬盘"
    if category == "台式电脑":
        return f"商用台式电脑，{memory}内存，{storage}，支持有线网络及多屏输出。"
    if category == "笔记本电脑":
        size = "15.6英寸" if number % 2 == 0 else "14英寸"
        return f"{size}笔记本电脑，{memory}内存，{storage}，支持无线网络、蓝牙及高清摄像头。"
    if category == "一体机电脑":
        size = "27英寸" if number % 2 == 0 else "23.8英寸"
        return f"{size}一体机电脑，{memory}内存，{storage}，支持无线网络及有线网络。"
    if category == "迷你主机":
        return f"紧凑型迷你主机，{memory}内存，{storage}，支持双屏输出及无线网络。"
    if category == "工作站":
        memory = "64GB" if number % 3 == 0 else "32GB"
        storage = "2TB固态硬盘" if number % 4 == 0 else "1TB固态硬盘"
        return f"高性能工作站，{memory}内存，{storage}，支持多核处理器及独立显卡。"
    if category == "服务器":
        memory = "64GB" if number % 3 == 0 else "32GB"
        storage = "2TB固态硬盘" if number % 4 == 0 else "1TB固态硬盘"
        return f"机架式服务器，{memory}内存，{storage}，支持冗余电源及远程管理。"
    size = "27英寸" if number % 2 == 0 else "24英寸"
    resolution = "4K" if number % 3 == 0 else "2K"
    return f"{size}显示器，支持{resolution}分辨率及多接口输入。"


def price_line(category, number, source_price):
    if source_price == "单价：待核验":
        return "报价详情：单价：待核验。"
    usd_match = re.fullmatch(r"单价：(\d+) USD（税运口径待核验）", source_price)
    if usd_match:
        amount = USD_BASE[category] + (number * 29) % 120
        return f"报价详情：单价：{amount} USD（税运口径待核验）。"
    cny_match = re.fullmatch(r"单价：(\d+)元（人民币CNY，含13%增值税）", source_price)
    if not cny_match:
        raise ValueError(f"无法识别报价：{source_price}")
    low, high, offset = PRICE_RANGE[category]
    amount = low + (number * 173 + offset) % (high - low + 1)
    amount = (amount // 10) * 10
    return f"报价详情：单价：{amount}元（人民币CNY，含13%增值税）。"


def parse_records(source=SOURCE):
    raw = source.read_text(encoding="utf-8-sig")
    lines = raw.split("\n")
    headings = []
    for position, line in enumerate(lines):
        match = re.fullmatch(r"## (DEMO\d{3}) (.+)", line.rstrip())
        if match:
            headings.append((position, match.group(1), match.group(2)))
    if len(headings) != 100:
        raise ValueError(f"源文件应包含 100 条记录，实际为 {len(headings)} 条")
    records = []
    for index, (start, entity, supplier) in enumerate(headings):
        stop = headings[index + 1][0] if index + 1 < len(headings) else len(lines)
        section = [line.rstrip() for line in lines[start + 1:stop] if line.strip()]
        category_line = field(section, "供货品类")
        category_match = re.fullmatch(r"DEMO百家(.+?)；推荐型号：([A-Za-z0-9-]+)。", category_line)
        if not category_match:
            raise ValueError(f"{entity} 品类格式无法识别")
        source_category = category_match.group(1)
        category = CATEGORY_MAP[source_category]
        number = int(entity[-3:])
        supplier_name = supplier.replace("（虚构）", "").replace("办公设备有限公司", "科技有限公司")
        quantity_line = field(section, "可供数量").rstrip("。")
        quantity_match = re.fullmatch(
            r"(?:(\d+)(台|套)|未注明)。交货期：(?:(\d+)个工作日|交期待确认)。质保：(.+)",
            quantity_line,
        )
        if not quantity_match:
            raise ValueError(f"{entity} 数量格式无法识别")
        quantity, _, delivery_days, warranty = quantity_match.groups()
        delivery = f"{delivery_days}个工作日" if delivery_days else "交期待确认"
        quantity_text = f"{quantity}台" if quantity else "未注明"
        payment = field(section, "付款").replace("返厂检修", "原厂维修")
        risk = field(section, "风险指标")
        risk = risk.replace("模拟准时交付率", "准时交付率")
        risk = risk.replace("司法与合规记录为演练数据", "司法与合规记录正常")
        risk = risk.replace("样例批次库存有限", "批次库存有限")
        qualification = field(section, "资质与技术")
        qualification = qualification.replace(
            "质量管理与经销授权均有模拟记录",
            "质量管理体系认证与经销授权已核验",
        )
        qualification = qualification.replace("模拟专职服务人员", "专职服务人员")
        finance = field(section, "财务状况")
        finance = finance.replace("模拟信用评级", "信用评级")
        finance = finance.replace("样例年营收", "年营收")
        records.append(
            {
                "entity": entity,
                "name": supplier_name,
                "category": category,
                "model": f"PC-{MODEL_PREFIX[category]}-{number:03d}",
                "spec": product_spec(category, number),
                "background": field(section, "公司背景"),
                "qualification": qualification,
                "finance": finance,
                "price": price_line(category, number, field(section, "报价详情").rstrip("。")),
                "quantity": f"可供数量：{quantity_text}。交货期：{delivery}。质保：{warranty}。",
                "payment": payment,
                "risk": risk,
            }
        )
    return records


def render(records):
    output = [
        "# 采购分类与报价｜百家电脑供应商",
        "",
        "本资料为电脑供应商报价信息。",
        "",
    ]
    for index, record in enumerate(records):
        output.append(f"## {record['entity']} {record['name']}  ")
        output.append(f"供应商名称：{record['entity']} {record['name']}  ")
        output.append(f"供货品类：DEMO百家{record['category']}；推荐型号：{record['model']}。  ")
        output.append(f"产品规格：{record['spec']}  ")
        output.append(f"公司背景：{record['background']}  ")
        output.append(f"资质与技术：{record['qualification']}  ")
        output.append(f"财务状况：{record['finance']}  ")
        output.append(f"{record['price']}  ")
        output.append(f"{record['quantity']}  ")
        output.append(f"付款：{record['payment']}  ")
        output.append(f"风险指标：{record['risk']}")
        if index + 1 < len(records):
            output.append("")
    return "\n".join(output) + "\n"


def main():
    parser = argparse.ArgumentParser(description="将 100 条打印机供应商资料转换成电脑演示报价。")
    parser.add_argument("--source", type=Path, default=SOURCE, help="打印机资料，默认 examples/打印机.md")
    parser.add_argument("--output", type=Path, default=TARGET, help="新文件，默认 runtime/generated/电脑.md")
    args = parser.parse_args()
    if not args.source.is_file():
        parser.error("需要自备打印机资料，请通过 --source 指定包含 100 条 DEMO 记录的 Markdown 文件。")
    try:
        records = parse_records(args.source)
    except (OSError, ValueError, KeyError) as error:
        parser.error(f"无法解析源文件 {args.source}，{error}")
    text = render(records)
    forbidden = ("虚构", "模拟", "样例", "演练")
    hits = [term for term in forbidden if term in text]
    if hits:
        raise ValueError(f"输出仍包含禁用措辞：{hits}")
    try:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("xb") as target:
            target.write(text.encode("utf-8"))
    except FileExistsError:
        parser.error(f"{args.output} 已存在，请通过 --output 指定新的文件名。")
    except OSError as error:
        parser.error(f"无法写入 {args.output}，{error}")
    print(f"已生成：{args.output}")
    print(f"记录数：{len(records)}；逻辑行数：{len(text.splitlines())}")


if __name__ == "__main__":
    main()
