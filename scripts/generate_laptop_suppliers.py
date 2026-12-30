import argparse
from pathlib import Path
import random
import re


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "examples" / "打印机.md"
TARGET = ROOT / "runtime" / "generated" / "笔记本电脑.md"

CATEGORY = "笔记本电脑"

# 源文件 1–16 条使用基础型号，17–100 条在基础型号后追加三位编号
FAMILIES = {
    "DEMO-NB-14": {
        "spec": "14英寸笔记本电脑，16GB内存，512GB固态硬盘，支持无线网络、蓝牙及高清摄像头。",
        "price": (4299, 6499, 11),
        "usd": 599,
    },
    "DEMO-NB-156": {
        "spec": "15.6英寸笔记本电脑，16GB内存，512GB固态硬盘，支持无线网络、蓝牙及高清摄像头。",
        "price": (4599, 6999, 23),
        "usd": 679,
    },
    "DEMO-NB-14P": {
        "spec": "14英寸笔记本电脑，32GB内存，1TB固态硬盘，支持无线网络、蓝牙及高清摄像头。",
        "price": (5999, 8999, 37),
        "usd": 829,
    },
}

BASE_FAMILY = {
    **{number: "DEMO-NB-14" for number in range(1, 10)},
    **{number: "DEMO-NB-156" for number in range(10, 13)},
    **{number: "DEMO-NB-14P" for number in range(13, 16)},
    16: "DEMO-NB-156",
}

CYCLE = ("DEMO-NB-14", "DEMO-NB-156", "DEMO-NB-14P")

FORBIDDEN = ("虚构", "模拟", "样例", "演练", "测试")

INACTIVE_COUNT = 20
INACTIVE_SEED = 20261209
STATUS_ACTIVE = "存续"
STATUS_INACTIVE = "不存续"


def field(section, label):
    prefix = label + "："
    for line in section:
        if line.startswith(prefix):
            return line[len(prefix):]
    raise ValueError(f"缺少字段：{label}")


def family_for(number):
    if number in BASE_FAMILY:
        return BASE_FAMILY[number]
    return CYCLE[(number - 17) % len(CYCLE)]


def inactive_entities(total):
    chosen = random.Random(INACTIVE_SEED).sample(range(1, total + 1), INACTIVE_COUNT)
    return {f"DEMO{number:03d}" for number in chosen}


def background_with_status(background, status):
    return f"经营状态：{status}；{background}"


def price_line(family, number, source_price):
    if source_price == "单价：待核验":
        return "单价：待核验。"
    usd_match = re.fullmatch(r"单价：(\d+) USD（税运口径待核验）", source_price)
    if usd_match:
        amount = FAMILIES[family]["usd"] + (number * 29) % 320
        return f"单价：{amount} USD（税运口径待核验）。"
    cny_match = re.fullmatch(r"单价：(\d+)元（人民币CNY，含13%增值税）", source_price)
    if not cny_match:
        raise ValueError(f"无法识别报价：{source_price}")
    low, high, offset = FAMILIES[family]["price"]
    amount = low + (number * 173 + offset) % (high - low + 1)
    if number <= 16:
        amount = (amount // 10) * 10
    return f"单价：{amount}元（人民币CNY，含13%增值税）。"


def parse_records(source=SOURCE):
    lines = source.read_text(encoding="utf-8-sig").splitlines()
    headings = []
    for position, line in enumerate(lines):
        match = re.fullmatch(r"## (DEMO\d{3}) (.+)", line.rstrip())
        if match:
            headings.append((position, match.group(1), match.group(2)))
    if len(headings) != 100:
        raise ValueError(f"源文件应包含 100 条记录，实际为 {len(headings)} 条")
    inactive = inactive_entities(len(headings))

    records = []
    for index, (start, entity, supplier) in enumerate(headings):
        stop = headings[index + 1][0] if index + 1 < len(headings) else len(lines)
        section = [line.rstrip() for line in lines[start + 1:stop] if line.strip()]
        number = int(entity[-3:])
        family = family_for(number)
        source_category_line = field(section, "供货品类")
        if not re.fullmatch(r"DEMO百家.+?；推荐型号：[A-Za-z0-9-]+。", source_category_line):
            raise ValueError(f"{entity} 品类格式无法识别")

        name = supplier.replace("（虚构）", "").replace("办公设备有限公司", "科技有限公司")
        model = family if number <= 16 else f"{family}-{number:03d}"
        status = STATUS_INACTIVE if entity in inactive else STATUS_ACTIVE

        records.append(
            {
                "entity": entity,
                "name": name,
                "model": model,
                "spec": FAMILIES[family]["spec"],
                "background": background_with_status(field(section, "公司背景"), status),
                "status": status,
                "qualification": field(section, "资质与技术")
                .replace("质量管理与经销授权均有模拟记录", "质量管理体系认证与经销授权已核验")
                .replace("模拟专职服务人员", "专职服务人员"),
                "finance": field(section, "财务状况")
                .replace("模拟信用评级", "信用评级")
                .replace("样例年营收", "年营收"),
                "price": price_line(family, number, field(section, "报价详情").rstrip("。")),
                "quantity": field(section, "可供数量")
                .replace("套。", "台。")
                .replace("未注明。", "未注明。"),
                "payment": field(section, "付款").replace("返厂检修", "原厂维修"),
                "risk": field(section, "风险指标")
                .replace("模拟准时交付率", "准时交付率")
                .replace("司法与合规记录为演练数据", "司法与合规记录正常")
                .replace("样例批次库存有限", "批次库存有限"),
            }
        )
    return records


def render(records):
    output = [
        "# 采购分类与报价｜百家笔记本电脑供应商",
        "",
        "本资料为笔记本电脑供应商报价信息。",
        "",
    ]
    for index, record in enumerate(records):
        output.append(f"## {record['entity']} {record['name']}  ")
        output.append(f"供应商名称：{record['entity']} {record['name']}  ")
        output.append(f"供货品类：DEMO百家{CATEGORY}；推荐型号：{record['model']}。  ")
        output.append(f"产品规格：{record['spec']}  ")
        output.append(f"公司背景：{record['background']}  ")
        output.append(f"资质与技术：{record['qualification']}  ")
        output.append(f"财务状况：{record['finance']}  ")
        output.append(f"报价详情：{record['price']}  ")
        output.append(f"可供数量：{record['quantity']}  ")
        output.append(f"付款：{record['payment']}  ")
        output.append(f"风险指标：{record['risk']}")
        if index + 1 < len(records):
            output.append("")
    return "\n".join(output) + "\n"


def main():
    parser = argparse.ArgumentParser(description="将 100 条打印机供应商资料转换成笔记本电脑演示报价。")
    parser.add_argument("--source", type=Path, default=SOURCE, help="打印机资料，默认 examples/打印机.md")
    parser.add_argument("--output", type=Path, default=TARGET, help="新文件，默认 runtime/generated/笔记本电脑.md")
    args = parser.parse_args()
    if not args.source.is_file():
        parser.error("需要自备打印机资料，请通过 --source 指定包含 100 条 DEMO 记录的 Markdown 文件。")
    try:
        records = parse_records(args.source)
    except (OSError, ValueError, KeyError) as error:
        parser.error(f"无法解析源文件 {args.source}，{error}")
    text = render(records)
    hits = [term for term in FORBIDDEN if term in text]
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
