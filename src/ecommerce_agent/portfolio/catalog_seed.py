"""Checked-in Demo catalog and normalized image integrity manifest."""
# ruff: noqa: RUF001

from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid5

from ecommerce_agent.commerce.shopping import ProductSpecifications
from ecommerce_agent.infrastructure.media.raster import PillowUploadNormalizer
from ecommerce_agent.media.assets import AssetError, NormalizedUpload
from ecommerce_agent.media.contracts import RasterImage
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_PRODUCT_ID, PORTFOLIO_PRODUCT_NAME

PORTFOLIO_CATALOG_NAMESPACE = UUID("e3200000-0000-4000-8000-000000000001")
ASSET_DIRECTORY = Path(__file__).resolve().parent / "assets"


@dataclass(frozen=True, slots=True)
class SeedProduct:
    sku: str
    name: str
    category: Literal["digital", "home", "daily"]
    description: str
    price_minor: int
    on_hand: int
    image_alt: str = ""
    image_sha256: str | None = None
    image_byte_size: int | None = None
    image_width: int = 1254
    image_height: int = 1254
    image_media_type: Literal["image/png"] = "image/png"
    specifications: ProductSpecifications = field(default_factory=ProductSpecifications)

    @property
    def has_image(self) -> bool:
        return self.image_sha256 is not None and self.image_byte_size is not None

    @property
    def product_id(self) -> UUID:
        return (
            PORTFOLIO_PRODUCT_ID
            if self.sku == "QL-ANC-01"
            else uuid5(PORTFOLIO_CATALOG_NAMESPACE, self.sku)
        )

    @property
    def image_request_id(self) -> UUID:
        return uuid5(PORTFOLIO_CATALOG_NAMESPACE, "image:" + self.sku)

    @property
    def image_file(self) -> str:
        return self.sku + ".png"

    @property
    def image_path(self) -> Path:
        return ASSET_DIRECTORY / self.image_file

    def matches_normalized(self, digest: str, byte_size: int) -> bool:
        """Accept only normalized encodings measured for the checked-in source."""
        other = _ADDITIONAL_DIGESTS.get(self.sku)
        return (
            (digest, byte_size) == (self.image_sha256, self.image_byte_size)
            or (
                other is not None
                and (digest, byte_size) == (other.linux_sha256, other.linux_byte_size)
            )
        )

    def known_png_variants(self) -> tuple[tuple[str, int], tuple[str, int]]:
        """The canonical upload input and prior Linux-normalized blob bytes."""
        if self.image_sha256 is None or self.image_byte_size is None:
            raise ValueError(f"Demo product has no image: {self.sku}")
        other = _ADDITIONAL_DIGESTS[self.sku]
        return (
            (self.image_sha256, self.image_byte_size),
            (other.linux_sha256, other.linux_byte_size),
        )


@dataclass(frozen=True, slots=True)
class _AdditionalDigests:
    linux_sha256: str
    linux_byte_size: int


# User-authorized synthetic catalog facts, not manufacturer measurements.
DRAFT_SPECIFICATIONS = ProductSpecifications(
    product_type="charger", weight_g=180, battery_hours=0,
    material="ABS 外壳与硅胶防滑底座", dimensions="11 × 9 × 12.5 cm",
    use_cases=("office", "home"), source="synthetic demo specifications",
)


PRODUCTS = (
    SeedProduct(
        "QL-ANC-01",
        PORTFOLIO_PRODUCT_NAME,
        "digital",
        "沉浸聆听日常声音。",
        29_900,
        24,
        "鼠尾草绿头戴式降噪耳机",
        "ac279f40c533a14e950efead8ba2dc0938cc2014c5dfd2be0e811d7ffc7f5474",
        1_857_008,
        specifications=ProductSpecifications(
            product_type="headphones", wearing_style="over_ear", weight_g=260,
            battery_hours=40, noise_cancelling=True, use_cases=("commute", "office", "travel"),
            material="ABS 外壳、铝合金头梁与软质耳垫", dimensions="19 × 17 × 8 cm",
            source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        "PF-DIG-SPEAKER-01",
        "便携蓝牙音箱",
        "digital",
        "轻巧随行的无线音箱。",
        21_900,
        24,
        "深灰色便携蓝牙音箱",
        "2e942b65b26f733261bee91077c57546c1e0c68a601e363f3277414d831baf4c",
        2_271_596,
        specifications=ProductSpecifications(
            product_type="speaker", weight_g=480, battery_hours=12,
            material="ABS 外壳与织物网罩", dimensions="18 × 7 × 7 cm",
            use_cases=("home", "travel"), source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        "PF-DIG-KEYBOARD-01",
        "桌面机械键盘",
        "digital",
        "适合桌面工作与书写的键盘。",
        39_900,
        24,
        "米白色与鼠尾草绿机械键盘",
        "c37404264d212bfe2c3a541efdd5464aa2e81288787ba8dffca573f1841a902e",
        2_052_186,
        specifications=ProductSpecifications(
            product_type="keyboard", weight_g=780, battery_hours=0,
            material="ABS 键帽与铝合金面板", dimensions="36 × 13 × 3.5 cm",
            use_cases=("office", "home", "gaming"), source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        "PF-DIG-CHARGER-01",
        "无线充电支架",
        "digital",
        "为桌面留出清爽空间。",
        13_900,
        24,
        "米白色无线充电支架",
        "8c8382fc6678a5930af00bfce342648f39a4babd74c6296668c045627f84cf35",
        1_567_177,
        specifications=DRAFT_SPECIFICATIONS,
    ),
    SeedProduct(
        "PF-HOME-LAMP-01",
        "暖光阅读台灯",
        "home",
        "柔和光线陪伴阅读。",
        18_900,
        24,
        "亮着暖光的米白色阅读台灯",
        "25dbfe6473312f0398f5897abd3438ae84fe1959ceb406980d1c904f5007a7ee",
        1_660_584,
        specifications=ProductSpecifications(
            product_type="lamp", weight_g=650, battery_hours=0,
            material="铝合金灯杆与 ABS 底座", dimensions="15 × 15 × 35 cm",
            use_cases=("home", "office"), source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        "PF-HOME-CUSHION-01",
        "亚麻靠枕",
        "home",
        "自然触感的居家靠枕。",
        8_900,
        24,
        "沙发上的原色亚麻靠枕",
        "8a8aacc79162f9b465cd13e9f3175ab2b05d650209291a964f02c2e9fd298a81",
        2_675_778,
        specifications=ProductSpecifications(
            product_type="cushion", weight_g=550,
            material="亚麻棉混纺面料与聚酯纤维填充", dimensions="45 × 45 × 12 cm",
            use_cases=("home",), source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        "PF-HOME-VASE-01",
        "陶瓷花瓶",
        "home",
        "适合单枝花材的陶瓷花瓶。",
        12_900,
        24,
        "木桌上的浅色陶瓷花瓶",
        "3559c09cc97d99119a32de2577e0c54223fc73eaa57c67ae11445a0adbf53e97",
        1_990_680,
        specifications=ProductSpecifications(
            product_type="vase", weight_g=620,
            material="釉面陶瓷", dimensions="直径 10 cm × 高 22 cm",
            use_cases=("home",), source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        "PF-HOME-TABLE-01",
        "木质边几",
        "home",
        "可放在沙发一侧的木质边几。",
        49_900,
        24,
        "浅橡木圆形边几",
        "30c17403a4ec0d8d5e8c27c83031abf1e033d4274b8a1307358f3dcab0203a6e",
        2_430_461,
        specifications=ProductSpecifications(
            product_type="table", weight_g=4500,
            material="橡木贴面桌面与实木桌腿", dimensions="直径 40 cm × 高 50 cm",
            use_cases=("home",), source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        "PF-DAILY-CUP-01",
        "随行保温杯",
        "daily",
        "适合日常携带的保温杯。",
        9_900,
        24,
        "带盖米白色随行保温杯",
        "701d7e1e02aa5ab63c744a4fe46f02b20b5417419a6ca5a1a9376bd1a71a5dc8",
        1_730_115,
        specifications=ProductSpecifications(
            product_type="cup", weight_g=320,
            material="304 不锈钢内胆与 PP 杯盖", dimensions="直径 7 cm × 高 22 cm",
            use_cases=("commute", "office", "travel"), source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        "PF-DAILY-UMBRELLA-01",
        "折叠雨伞",
        "daily",
        "方便收纳的轻巧雨伞。",
        7_900,
        24,
        "收拢的鼠尾草绿折叠雨伞",
        "7c18bf52fbf6184a5cdf4c6a7305724ec80dedfc5c982c369fe03c58771fd4d4",
        2_132_103,
        specifications=ProductSpecifications(
            product_type="umbrella", weight_g=280,
            material="聚酯纤维伞面与铝合金伞骨", dimensions="收拢长 25 cm；展开直径 95 cm",
            use_cases=("commute", "travel"), source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        "PF-DAILY-TOTE-01",
        "帆布收纳包",
        "daily",
        "装下随身小物的帆布包。",
        11_900,
        24,
        "木凳上的原色帆布收纳包",
        "ea41b3d3c0577d7d2674bc419b9f522988ce50026565a9e02218a7d7c5bcdad8",
        2_153_774,
        specifications=ProductSpecifications(
            product_type="bag", weight_g=360,
            material="棉帆布", dimensions="35 × 30 × 12 cm",
            use_cases=("commute", "office", "travel"), source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        "PF-DAILY-DIFFUSER-01",
        "香氛扩香器",
        "daily",
        "简洁外形的家用扩香器。",
        14_900,
        24,
        "浅色玻璃瓶与藤条香氛扩香器",
        "616115d0a813f91fc30fa860cff66b30219693a4c1c0b02d95a7f5315a9dd0ef",
        1_655_186,
        specifications=ProductSpecifications(
            product_type="diffuser", weight_g=420,
            material="玻璃瓶与藤条", dimensions="瓶身直径 7 cm × 高 12 cm；含藤条高 25 cm",
            use_cases=("home", "office"), source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        sku="PF-DIG-HEADPHONES-LIGHT-01",
        name="轻行头戴耳机（合成样品）",
        category="digital",
        description="作品集合成耳机样品；重量和续航为筛选与比较使用的演示规格。",
        price_minor=24_900,
        on_hand=24,
        image_alt="浅色头戴耳机实物照片（合成样品示意图）",
        image_sha256="780a4cd9f7502b73c4ada777d8782e4cf2c39e754f341f1ce4246e2548d62a67",
        image_byte_size=1_482_679,
        specifications=ProductSpecifications(
            product_type="headphones", wearing_style="over_ear", weight_g=210,
            battery_hours=32, noise_cancelling=False, use_cases=("commute", "office", "travel"),
            material="ABS 外壳与织物耳垫", dimensions="19 × 17 × 7.5 cm",
            source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        sku="PF-DIG-HEADPHONES-TRAVEL-01",
        name="旅途头戴降噪耳机（合成样品）",
        category="digital",
        description="作品集合成耳机样品；降噪、重量和续航为演示规格，适用场景含通勤和旅行。",
        price_minor=34_900,
        on_hand=24,
        image_alt="深色头戴耳机实物照片（合成样品示意图）",
        image_sha256="56ace8db1d7b90e6ad48a4a0cb37a72927d29b678947936c6621a81e4b3c6b83",
        image_byte_size=1_300_189,
        specifications=ProductSpecifications(
            product_type="headphones", wearing_style="over_ear", weight_g=265,
            battery_hours=48, noise_cancelling=True, use_cases=("commute", "office", "travel"),
            material="ABS 外壳、铝合金头梁与软质耳垫", dimensions="19.5 × 18 × 8.5 cm",
            source="synthetic demo specifications",
        ),
    ),
    SeedProduct(
        sku="PF-DIG-HEADPHONES-IN-EAR-01",
        name="随行入耳耳机（合成样品）",
        category="digital",
        description="作品集合成入耳耳机样品；降噪、重量和续航为演示规格，适用场景含运动和通勤。",
        price_minor=19_900,
        on_hand=24,
        image_alt="白色入耳耳机与充电盒实物照片（合成样品示意图）",
        image_sha256="e99b707481f94db117ff43ad5413576d52f45d5ffa8e9b4fa883fb0ac153b068",
        image_byte_size=1_604_903,
        specifications=ProductSpecifications(
            product_type="headphones", wearing_style="in_ear", weight_g=46,
            battery_hours=24, noise_cancelling=True, use_cases=("commute", "sport", "travel"),
            material="ABS 外壳与硅胶耳塞", dimensions="充电盒 6.5 × 4.5 × 2.8 cm",
            source="synthetic demo specifications",
        ),
    ),
)


# Pillow 12.3.0 uses zlib-ng 1.3.1 on Windows and zlib 1.3.1 in the
# Linux runtime image. The same source pixels have two exact PNG encodings.
# The Windows encoding is the checked-in canonical upload input on SeedProduct.
# The Linux encoding is also bundled for exact recovery of earlier Demo blobs.
# Neither digest is computed from a mutable source at runtime.
_ADDITIONAL_DIGESTS: dict[str, _AdditionalDigests] = {
    "PF-DIG-HEADPHONES-LIGHT-01": _AdditionalDigests(
        "b71f23b44768e4ec0b6d320a5ba25a7705dc475d9ccc1faa6c1044164c8b9b4d",
        1_507_132,
    ),
    "PF-DIG-HEADPHONES-TRAVEL-01": _AdditionalDigests(
        "01b9ce704d9d14194d8cdbee2bb463851773a2d5a6360ba0a7facad42570cf0f",
        1_330_960,
    ),
    "PF-DIG-HEADPHONES-IN-EAR-01": _AdditionalDigests(
        "5181077c26104461f838ad8e68a40865094c43e30e6caee971109222b7cd66ce",
        1_618_127,
    ),
    "QL-ANC-01": _AdditionalDigests(
        "837dcf00de9006b6c0ea598092b033cacbfc542c222e2669b0c28394db19609e",
        1_852_177,
    ),
    "PF-DIG-SPEAKER-01": _AdditionalDigests(
        "199b3658b702745238ab8c109680a979ecbf40c67763e339f04236c9ed3e88bb",
        2_281_948,
    ),
    "PF-DIG-KEYBOARD-01": _AdditionalDigests(
        "c27005c4d402144a7977c9e6167962e60499a33cb72aecc311496087d9e8a771",
        2_054_831,
    ),
    "PF-DIG-CHARGER-01": _AdditionalDigests(
        "b7770c39c5cb9ae1c7e43e67c5fc9829a79d644278e99f8b3b5fe88cae2453ee",
        1_563_565,
    ),
    "PF-HOME-LAMP-01": _AdditionalDigests(
        "0cb1f678d23b1555882582564a2a725735bea5e6196729f58e94e77c4d460e70",
        1_643_357,
    ),
    "PF-HOME-CUSHION-01": _AdditionalDigests(
        "4e2476f614536caa41d522bdd85056a50d26423e112d8ca53574642375d2b3f2",
        2_710_350,
    ),
    "PF-HOME-VASE-01": _AdditionalDigests(
        "e878edd936993cef217289435bc0057587762d44a07d6f2c3633cf93fdb44fe9",
        1_971_441,
    ),
    "PF-HOME-TABLE-01": _AdditionalDigests(
        "0c9096023c4aba9f3f64972f2d8b1f1cf2a682efa26b1b6ad717f71436ec03fb",
        2_436_924,
    ),
    "PF-DAILY-CUP-01": _AdditionalDigests(
        "e20c8cfdec86b8c5443f2d0784b21772a5e485d24579250833d6f382f50b31c8",
        1_719_844,
    ),
    "PF-DAILY-UMBRELLA-01": _AdditionalDigests(
        "1f0a4cc735878dff8943cd5d2224e79368cb8b3cfca71e9293bb618eebd41115",
        2_136_648,
    ),
    "PF-DAILY-TOTE-01": _AdditionalDigests(
        "7404de6bf94a81666bbb2acc0f0253d3331679698f67db66b2d35c550b0b20c8",
        2_164_116,
    ),
    "PF-DAILY-DIFFUSER-01": _AdditionalDigests(
        "474af5d79fe69d85238ef2cad394b4ca06270d5e22059f256be7daa0b479cb46",
        1_644_500,
    ),
}


def verified_png_bytes(
    product: SeedProduct, digest: str, byte_size: int, *, directory: Path = ASSET_DIRECTORY
) -> RasterImage:
    """Read only one of the two exact, checked-in Demo PNG encodings."""
    linux = _ADDITIONAL_DIGESTS.get(product.sku)
    if (digest, byte_size) == (product.image_sha256, product.image_byte_size):
        filename = product.image_file
    elif linux is not None and (digest, byte_size) == (
        linux.linux_sha256, linux.linux_byte_size
    ):
        filename = product.sku + "-linux.png"
    else:
        raise ValueError(f"Demo image verification failed: {product.sku}")
    try:
        data = (directory / filename).read_bytes()
        if len(data) != byte_size or sha256(data).hexdigest() != digest:
            raise ValueError
    except (OSError, ValueError) as exc:
        raise ValueError(f"Demo image verification failed: {product.sku}") from exc
    return RasterImage(data=data, media_type=product.image_media_type)


async def verified_image(
    product: SeedProduct, *, directory: Path = ASSET_DIRECTORY
) -> NormalizedUpload:
    """Verify both bundled encodings and the current normalizer output."""
    try:
        if product.image_sha256 is None or product.image_byte_size is None:
            raise ValueError
        source = verified_png_bytes(
            product, product.image_sha256, product.image_byte_size, directory=directory
        )
        linux = _ADDITIONAL_DIGESTS[product.sku]
        verified_png_bytes(
            product, linux.linux_sha256, linux.linux_byte_size, directory=directory
        )
        normalized = await PillowUploadNormalizer().normalize(
            source
        )
        if (
            normalized.image.media_type != product.image_media_type
            or not product.matches_normalized(
                sha256(normalized.image.data).hexdigest(), len(normalized.image.data)
            )
            or normalized.width != product.image_width
            or normalized.height != product.image_height
        ):
            raise ValueError
    except (OSError, ValueError, AssetError) as exc:
        raise ValueError(f"Demo image verification failed: {product.sku}") from exc
    return normalized
