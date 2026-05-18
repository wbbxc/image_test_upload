"""
支持第三方 API 的 GPT-Image-2 图像生成 Web 应用 (Streamlit) - 本地化与增强版
-----------------------------------------------------------
使用第三方 OpenAI 兼容接口（如 /v1/images/generations 等）
模型默认: gpt-image-2（可自定义）
功能: 文生图、图像编辑（遮罩）、图像变体 + 历史记录
增强功能：
    1. 配置自动保存到本地 config.json，启动时自动加载
    2. 所有生成/编辑的图片自动保存到 image/ 文件夹，历史记录通过路径引用并持久化到 history.json
    3. 图片尺寸同时支持常规比例（4:3, 16:9 等）与像素值
    4. 更丰富的 HTTP 状态码错误处理，帮助快速定位问题
    5. 多图生成自动补全，指数退避重试机制
"""
import streamlit as st
import base64
import time
import json
import os
from datetime import datetime
from io import BytesIO
from PIL import Image
from openai import OpenAI, APIStatusError, APITimeoutError, APIConnectionError
from psd_tools import PSDImage

# ===================== 常量定义 =====================
CONFIG_FILE = "config.json"
HISTORY_FILE = "history.json"
IMAGE_DIR = "image"

# 确保图片存储目录存在
os.makedirs(IMAGE_DIR, exist_ok=True)

# ===================== 页面配置 =====================
st.set_page_config(page_title="GPT-Image-2 图像生成器 (第三方)", layout="wide")
st.title("🎨 GPT-Image-2 图像生成器 (第三方 API)")
st.markdown("通过第三方 OpenAI 兼容 API，使用 `gpt-image-2` 模型生成、编辑图像。")

# ===================== 配置与历史记录辅助函数 =====================
def load_config_from_file():
    """从 config.json 加载配置字典"""
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_config_to_file(config_dict):
    """保存配置字典到 config.json"""
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config_dict, f, indent=2, ensure_ascii=False)

def get_config(key, default=None):
    """优先从 session_state 获取配置，否则从文件获取，否则返回默认值"""
    if key in st.session_state:
        return st.session_state[key]
    config = load_config_from_file()
    if key in config:
        st.session_state[key] = config[key]
        return config[key]
    return default

def set_config_and_save(key, value):
    """同时更新 session_state 和配置文件"""
    st.session_state[key] = value
    config = load_config_from_file()
    config[key] = value
    save_config_to_file(config)

def load_history_from_file():
    """从 history.json 加载历史记录列表"""
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return []

def save_history_to_file(history):
    """将历史记录列表写入 history.json"""
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2, ensure_ascii=False)

# ===================== 会话状态初始化 =====================
# 历史记录（从文件加载，支持持久化）
if "history" not in st.session_state:
    st.session_state.history = load_history_from_file()

# 配置项初始化（从文件或使用默认值）
config_defaults = {
    "api_base": "https://your-api.com/v1",
    "api_key": "",
    "model_name": "gpt-image-2",
    "max_retries": 3,
    "retry_delay": 2
}
for key, val in config_defaults.items():
    if key not in st.session_state:
        st.session_state[key] = get_config(key, val)

# ===================== 侧边栏 – 连接配置（使用表单持久化） =====================
st.sidebar.header("🔧 第三方 API 配置")

with st.sidebar.form(key="config_form"):
    api_base = st.text_input(
        "API Base URL",
        value=st.session_state.api_base,
        placeholder="https://your-api.com/v1",
        help="第三方 OpenAI 兼容接口的 Base URL，例如 https://api.example.com/v1"
    )
    api_key = st.text_input(
        "API Key",
        type="password",
        value=st.session_state.api_key,
        help="第三方服务的 API 密钥"
    )
    model_name = st.text_input(
        "模型名称",
        value=st.session_state.model_name,
        help="默认使用 gpt-image-2，可根据服务商要求修改"
    )
    max_retries = st.number_input(
        "最大重试次数",
        min_value=0,
        max_value=5,
        value=int(st.session_state.max_retries),
        help="当遇到 502/503/504 等临时性服务端错误时，自动重试的次数"
    )
    retry_delay = st.number_input(
        "初始重试延迟（秒）",
        min_value=1,
        max_value=30,
        value=int(st.session_state.retry_delay),
        help="首次重试前的等待时间，后续重试会以此为基础指数增长"
    )

    submitted = st.form_submit_button("💾 保存配置")
    if submitted:
        # 持久化到 session_state 和文件
        set_config_and_save("api_base", api_base)
        set_config_and_save("api_key", api_key)
        set_config_and_save("model_name", model_name)
        set_config_and_save("max_retries", max_retries)
        set_config_and_save("retry_delay", retry_delay)
        st.success("配置已保存！")
        st.rerun()

# 运行时使用的配置直接从 session_state 读取
api_base = st.session_state.api_base
api_key = st.session_state.api_key
model_name = st.session_state.model_name
max_retries = int(st.session_state.max_retries)
retry_delay = st.session_state.retry_delay

# 检查必要配置
if not api_key:
    st.warning("请先在侧边栏输入 API Key 并保存配置。")
    st.stop()
if not api_base:
    st.warning("请输入第三方 API 的 Base URL 并保存配置。")
    st.stop()

# 初始化 OpenAI 客户端（指向第三方服务）
client = OpenAI(api_key=api_key, base_url=api_base)

# ===================== 工具函数 =====================
def encode_image_to_data_uri(image: Image.Image, format: str = "PNG") -> str:
    """PIL Image → base64 data URI"""
    buffered = BytesIO()
    image.save(buffered, format=format)
    b64_str = base64.b64encode(buffered.getvalue()).decode()
    mime = f"image/{format.lower()}"
    return f"data:{mime};base64,{b64_str}"

def image_to_bytes(image: Image.Image) -> BytesIO:
    """PIL Image → BytesIO (用于下载按钮)"""
    buf = BytesIO()
    image.save(buf, format="PNG")
    buf.seek(0)
    return buf

def create_psd_bytes(images: list, layer_names: list = None) -> BytesIO:
    """将多张 PIL Image 合并为 PSD 文件（每张一个图层），返回 BytesIO。
    兼容 Adobe Photoshop 打开。"""
    if not images:
        return BytesIO()

    # 以最大尺寸作为画布
    max_w = max(img.width for img in images)
    max_h = max(img.height for img in images)

    psd = PSDImage.new('RGBA', (max_w, max_h))

    for i, img in enumerate(images):
        img_rgba = img.convert("RGBA").resize((max_w, max_h), Image.LANCZOS)
        name = layer_names[i] if layer_names and i < len(layer_names) else f"Layer {i + 1}"
        psd.create_pixel_layer(img_rgba, name=name)

    buf = BytesIO()
    psd.save(buf)
    buf.seek(0)
    return buf

def save_image_to_disk(img_data: bytes, prefix: str = "img") -> str:
    """将图片字节数据保存到 image/ 目录，返回相对路径"""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    filename = f"{prefix}_{timestamp}.png"
    filepath = os.path.join(IMAGE_DIR, filename)
    with open(filepath, "wb") as f:
        f.write(img_data)
    return filepath

def save_to_history(image_bytes: bytes, prompt: str, source: str, size: str):
    """将生成的图片保存到磁盘，并将路径等信息加入历史记录（同时持久化到文件）"""
    # 根据来源使用不同前缀
    prefix_map = {
        "文生图": "text2img",
        "图像编辑": "edit",
        "图像变体": "var"
    }
    prefix = prefix_map.get(source, "img")
    filepath = save_image_to_disk(image_bytes, prefix=prefix)

    record = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "prompt": prompt,
        "image_path": filepath,   # 图片存储路径（相对于应用根目录）
        "source": source,
        "size": size
    }
    st.session_state.history.append(record)
    # 持久化到 JSON 文件
    save_history_to_file(st.session_state.history)

def handle_api_call_with_retry(api_func, *args, **kwargs):
    """
    包装 API 调用，添加重试机制。
    当遇到可重试的状态码 (502, 503, 504) 或网络错误时，
    会使用指数退避策略自动重试。
    """
    last_exception = None
    for attempt in range(max_retries + 1):
        try:
            return api_func(*args, **kwargs)
        except APIStatusError as e:
            if e.status_code in [502, 503, 504]:
                if attempt < max_retries:
                    delay = retry_delay * (2 ** attempt)
                    st.warning(
                        f"⚠️ 服务暂时不可用 (状态码: {e.status_code})。"
                        f"正在进行第 {attempt + 1}/{max_retries} 次重试，等待 {delay:.1f} 秒..."
                    )
                    time.sleep(delay)
                    last_exception = e
                    continue
            raise e
        except (APITimeoutError, APIConnectionError) as e:
            if attempt < max_retries:
                delay = retry_delay * (2 ** attempt)
                st.warning(
                    f"⚠️ 网络连接问题。正在进行第 {attempt + 1}/{max_retries} 次重试，等待 {delay:.1f} 秒..."
                )
                time.sleep(delay)
                last_exception = e
                continue
            raise e
    raise last_exception

def show_api_error(e: APIStatusError):
    """根据 API 状态码显示详细的错误信息"""
    status_code = e.status_code
    if status_code == 400:
        st.error(f"❌ 请求无效 (400)：可能是提示词违规或参数格式错误。详细信息：{e.message}")
    elif status_code == 401:
        st.error(f"🔑 认证失败 (401)：请检查 API Key 是否正确。")
    elif status_code == 402:
        st.error(f"💰 需要付费 (402)：账户余额不足或计划受限。")
    elif status_code == 403:
        st.error(f"🚫 禁止访问 (403)：API Key 无权使用该资源或端点。")
    elif status_code == 404:
        st.error(f"🔍 端点不存在 (404)：请检查 API Base URL 和模型名称是否正确。")
    elif status_code == 413:
        st.error(f"📦 请求体过大 (413)：上传的图片可能太大了。")
    elif status_code == 415:
        st.error(f"📎 不支持的媒体类型 (415)：图片格式可能不正确。")
    elif status_code == 422:
        st.error(f"🧩 请求参数错误 (422)：提供的参数无法处理。详细信息：{e.message}")
    elif status_code == 429:
        st.error(f"⏳ 请求过于频繁 (429)：请稍后重试。")
    elif status_code in [500, 502, 503, 504]:
        st.error(f"⚙️ 服务器错误 ({status_code})：第三方服务暂时不可用，请稍后再试。")
    else:
        st.error(f"❌ API 请求失败 (状态码: {status_code})：{e.message}")

def get_size_options():
    """返回尺寸选项列表（包含常用比例和数值）"""
    return {
        "1024x1024 (1:1)": "1024x1024",
        "1024x768 (4:3)": "1024x768",
        "1024x576 (16:9)": "1024x576",
        "1024x1536 (2:3)": "1024x1536",
        "1536x1024 (3:2)": "1536x1024",
        "自定义": "__custom__"
    }

def size_selector_component(label="图片尺寸", key_prefix="size"):
    """
    返回用户选择的尺寸字符串。
    如果选择自定义，则显示输入框让用户输入像素尺寸。
    """
    opts = get_size_options()
    choice = st.selectbox(
        label,
        list(opts.keys()),
        index=0,
        key=f"{key_prefix}_select"
    )
    if opts[choice] == "__custom__":
        custom = st.text_input("自定义尺寸 (如 1280x720)", value="1024x1024", key=f"{key_prefix}_custom")
        return custom
    else:
        return opts[choice]

# ===================== 功能选项卡 =====================
tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs(["📝 文生图", "🎨 图片融合", "✏️ 提示词修改", "✂️ 图像编辑（遮罩）", "🔄 图像变体", "📋 历史记录"])

# ---------- Tab1: 文生图 ----------
with tab1:
    st.subheader("文字描述生成图片")
    prompt = st.text_area("输入提示词",
                          "A serene mountain lake at sunrise, digital painting",
                          height=100)
    col1, col2 = st.columns(2)
    with col1:
        size = size_selector_component("图片尺寸", "size_text")
    with col2:
        n = st.number_input("生成数量", min_value=1, max_value=4, value=1, key="n_text")

    if st.button("生成图片", type="primary", key="gen_text"):
        if not prompt:
            st.warning("请输入提示词。")
        else:
            with st.spinner("正在调用第三方 API 生成图片..."):
                try:
                    all_images = []  # 存储图片的字节数据
                    response = handle_api_call_with_retry(
                        client.images.generate,
                        model=model_name,
                        prompt=prompt,
                        size=size,
                        n=min(n, 4),
                        response_format="b64_json"
                    )
                    for img_obj in response.data:
                        all_images.append(base64.b64decode(img_obj.b64_json))

                    # 若返回数量不足，自动补全
                    while len(all_images) < n:
                        remaining = n - len(all_images)
                        st.info(f"API 返回 {len(all_images)} 张，正在补全剩余 {remaining} 张...")
                        extra = handle_api_call_with_retry(
                            client.images.generate,
                            model=model_name,
                            prompt=prompt,
                            size=size,
                            n=1,
                            response_format="b64_json"
                        )
                        if not extra.data or not extra.data[0].b64_json:
                            st.warning("补齐请求未返回图片，终止生成。")
                            break
                        all_images.append(base64.b64decode(extra.data[0].b64_json))

                    if all_images:
                        cols = st.columns(len(all_images))
                        for idx, img_data in enumerate(all_images):
                            img = Image.open(BytesIO(img_data))
                            with cols[idx]:
                                st.image(img, caption=f"生成结果 {idx+1}", use_container_width=True)
                                buf = image_to_bytes(img)
                                st.download_button(
                                    label=f"下载图片 {idx+1}",
                                    data=buf,
                                    file_name=f"generated_{idx+1}.png",
                                    mime="image/png"
                                )
                            # 保存图片到 image/ 并记录历史（持久化）
                            save_to_history(
                                image_bytes=img_data,
                                prompt=prompt,
                                source="文生图",
                                size=size
                            )
                        # PSD 分层下载
                        pil_images = [Image.open(BytesIO(d)) for d in all_images]
                        layer_names = [f"Generated {i+1}" for i in range(len(pil_images))]
                        psd_buf = create_psd_bytes(pil_images, layer_names)
                        st.download_button(
                            label="📥 下载PSD（分层）",
                            data=psd_buf,
                            file_name="generated_layers.psd",
                            mime="application/octet-stream",
                            key="psd_text2img"
                        )
                        if len(all_images) < n:
                            st.warning(f"最终仅生成 {len(all_images)} 张图片，未达到设定数量 {n}，请检查 API 限制。")
                    else:
                        st.error("未生成任何图片。")
                except APIStatusError as e:
                    show_api_error(e)
                except (APITimeoutError, APIConnectionError) as e:
                    st.error(f"🌐 网络连接错误：{e}")
                    st.info("请检查：\n1. API Base URL 是否正确\n2. 网络连接是否正常\n3. 第三方服务是否可访问")
                except Exception as e:
                    st.error(f"生成失败: {e}")

# ---------- Tab2: 图片融合 ----------
with tab2:
    st.subheader("多图融合")
    st.caption("上传两张图片，通过提示词将内容、风格或元素融合在一起")
    col_fuse1, col_fuse2 = st.columns(2)
    with col_fuse1:
        fuse_img1 = st.file_uploader("上传图片 1", type=["png", "jpg", "jpeg"], key="fuse_img1")
    with col_fuse2:
        fuse_img2 = st.file_uploader("上传图片 2", type=["png", "jpg", "jpeg"], key="fuse_img2")
    fuse_prompt = st.text_area(
        "融合提示词（描述如何融合两张图片）",
        placeholder="例如：将图片1的人物放入图片2的场景中，保持自然光影效果",
        height=80,
        key="fuse_prompt"
    )
    size_fuse = size_selector_component("输出尺寸", "size_fuse")

    if st.button("开始融合", type="primary", key="fuse_btn"):
        if not fuse_img1 or not fuse_img2:
            st.warning("请上传两张图片。")
        elif not fuse_prompt.strip():
            st.warning("请输入融合提示词。")
        else:
            with st.spinner("正在融合图片..."):
                try:
                    img1_pil = Image.open(fuse_img1).convert("RGBA")
                    img2_pil = Image.open(fuse_img2).convert("RGBA")

                    # 将两张图拼接为一张作为参考输入
                    max_h = max(img1_pil.height, img2_pil.height)
                    img1_resized = img1_pil.resize(
                        (int(img1_pil.width * max_h / img1_pil.height), max_h), Image.LANCZOS)
                    img2_resized = img2_pil.resize(
                        (int(img2_pil.width * max_h / img2_pil.height), max_h), Image.LANCZOS)
                    combined_w = img1_resized.width + img2_resized.width
                    combined = Image.new("RGBA", (combined_w, max_h))
                    combined.paste(img1_resized, (0, 0))
                    combined.paste(img2_resized, (img1_resized.width, 0))

                    combined_buf = BytesIO()
                    combined.save(combined_buf, format="PNG")
                    combined_buf.name = "combined.png"
                    combined_buf.seek(0)

                    response = handle_api_call_with_retry(
                        client.images.edit,
                        model=model_name,
                        image=combined_buf,
                        prompt=fuse_prompt.strip(),
                        size=size_fuse,
                        n=1,
                        response_format="b64_json"
                    )
                    b64_result = response.data[0].b64_json
                    img_bytes = base64.b64decode(b64_result)
                    img_result = Image.open(BytesIO(img_bytes))
                    st.image(img_result, caption="融合结果", use_container_width=True)
                    buf = image_to_bytes(img_result)
                    st.download_button("下载融合结果", data=buf, file_name="fused.png", mime="image/png")
                    # PSD 分层下载
                    psd_buf = create_psd_bytes(
                        [img1_pil, img2_pil, img_result],
                        ["Image 1", "Image 2", "Fused Result"]
                    )
                    st.download_button(
                        "📥 下载PSD（原图+融合结果分层）",
                        data=psd_buf,
                        file_name="fused_layers.psd",
                        mime="application/octet-stream",
                        key="psd_fuse"
                    )
                    save_to_history(
                        image_bytes=img_bytes,
                        prompt=f"(图片融合) {fuse_prompt.strip()}",
                        source="图片融合",
                        size=size_fuse
                    )
                except APIStatusError as e:
                    show_api_error(e)
                except (APITimeoutError, APIConnectionError) as e:
                    st.error(f"🌐 网络连接错误：{e}")
                except Exception as e:
                    st.error(f"融合失败: {e}")

# ---------- Tab3: 提示词修改 ----------
with tab3:
    st.subheader("图片提示词修改")
    st.caption("上传一张图片，通过提示词直接修改图片内容（无需遮罩）")
    uploaded_modify = st.file_uploader("上传图片 (PNG/JPG)",
                                       type=["png", "jpg", "jpeg"], key="modify_img")
    modify_prompt = st.text_area(
        "修改提示词（描述你想要的修改）",
        placeholder="例如：把背景换成星空、给人物加上墨镜、将画面风格改为水彩画",
        height=80,
        key="modify_prompt"
    )
    size_modify = size_selector_component("输出尺寸", "size_modify")

    if st.button("开始修改", type="primary", key="modify_btn"):
        if not uploaded_modify:
            st.warning("请上传一张图片。")
        elif not modify_prompt.strip():
            st.warning("请输入修改提示词。")
        else:
            with st.spinner("正在修改图片..."):
                try:
                    modify_img = Image.open(uploaded_modify).convert("RGBA")
                    modify_buf = BytesIO()
                    modify_img.save(modify_buf, format="PNG")
                    modify_buf.name = "image.png"
                    modify_buf.seek(0)

                    response = handle_api_call_with_retry(
                        client.images.edit,
                        model=model_name,
                        image=modify_buf,
                        prompt=modify_prompt.strip(),
                        size=size_modify,
                        n=1,
                        response_format="b64_json"
                    )
                    b64_result = response.data[0].b64_json
                    img_bytes = base64.b64decode(b64_result)
                    img_result = Image.open(BytesIO(img_bytes))

                    col_before, col_after = st.columns(2)
                    with col_before:
                        st.image(modify_img, caption="原图", use_container_width=True)
                    with col_after:
                        st.image(img_result, caption="修改结果", use_container_width=True)

                    buf = image_to_bytes(img_result)
                    st.download_button("下载修改结果", data=buf, file_name="modified.png", mime="image/png")
                    # PSD 分层下载
                    psd_buf = create_psd_bytes(
                        [modify_img, img_result],
                        ["Original", "Modified"]
                    )
                    st.download_button(
                        "📥 下载PSD（原图+修改结果分层）",
                        data=psd_buf,
                        file_name="modified_layers.psd",
                        mime="application/octet-stream",
                        key="psd_modify"
                    )
                    save_to_history(
                        image_bytes=img_bytes,
                        prompt=f"(提示词修改) {modify_prompt.strip()}",
                        source="提示词修改",
                        size=size_modify
                    )
                except APIStatusError as e:
                    show_api_error(e)
                except (APITimeoutError, APIConnectionError) as e:
                    st.error(f"🌐 网络连接错误：{e}")
                except Exception as e:
                    st.error(f"修改失败: {e}")

# ---------- Tab4: 图像编辑（基于遮罩） ----------
with tab4:
    st.subheader("基于遮罩的局部编辑")
    st.markdown("上传**原图**和**遮罩图**（透明区域表示需要修改的部分），并描述期望的修改。")
    col_img, col_mask = st.columns(2)
    with col_img:
        uploaded_image = st.file_uploader("上传原图 (PNG/JPG，推荐正方形)",
                                          type=["png", "jpg", "jpeg"], key="edit_img")
    with col_mask:
        uploaded_mask = st.file_uploader("上传遮罩图 (PNG，透明区域=编辑区域)",
                                         type=["png"], key="edit_mask")
    prompt_edit = st.text_area("编辑提示词",
                               "Replace the background with a starry night sky",
                               height=80, key="prompt_edit")
    size_edit = size_selector_component("输出尺寸", "size_edit")

    if st.button("开始编辑", type="primary", key="edit_btn"):
        if not uploaded_image or not uploaded_mask:
            st.warning("请上传原图和遮罩图。")
        else:
            with st.spinner("正在调用第三方 API 编辑图像..."):
                try:
                    orig_img = Image.open(uploaded_image).convert("RGBA")
                    mask_img = Image.open(uploaded_mask).convert("RGBA")
                    if orig_img.size != mask_img.size:
                        st.warning("原图与遮罩尺寸不同，已自动调整遮罩尺寸。")
                        mask_img = mask_img.resize(orig_img.size, Image.LANCZOS)
                    orig_buf = BytesIO()
                    orig_img.save(orig_buf, format="PNG")
                    orig_buf.name = "image.png"
                    orig_buf.seek(0)

                    mask_buf = BytesIO()
                    mask_img.save(mask_buf, format="PNG")
                    mask_buf.name = "mask.png"
                    mask_buf.seek(0)

                    response = handle_api_call_with_retry(
                        client.images.edit,
                        model=model_name,
                        image=orig_buf,
                        mask=mask_buf,
                        prompt=prompt_edit,
                        size=size_edit,
                        n=1,
                        response_format="b64_json"
                    )
                    b64_result = response.data[0].b64_json
                    img_bytes = base64.b64decode(b64_result)
                    img_result = Image.open(BytesIO(img_bytes))
                    st.image(img_result, caption="编辑结果", use_container_width=True)
                    buf = image_to_bytes(img_result)
                    st.download_button("下载编辑后图片", data=buf, file_name="edited.png", mime="image/png")
                    # PSD 分层下载（原图 + 编辑结果）
                    psd_buf = create_psd_bytes(
                        [orig_img, img_result],
                        ["Original", "Edited"]
                    )
                    st.download_button(
                        "📥 下载PSD（原图+编辑结果分层）",
                        data=psd_buf,
                        file_name="edited_layers.psd",
                        mime="application/octet-stream",
                        key="psd_edit"
                    )
                    # 存入本地及历史
                    save_to_history(
                        image_bytes=img_bytes,
                        prompt=prompt_edit,
                        source="图像编辑",
                        size=size_edit
                    )
                except APIStatusError as e:
                    show_api_error(e)
                except (APITimeoutError, APIConnectionError) as e:
                    st.error(f"🌐 网络连接错误：{e}")
                except Exception as e:
                    st.error(f"编辑失败: {e}")

# ---------- Tab5: 图像变体 ----------
with tab5:
    st.subheader("根据已有图片生成相似变体")
    st.caption("基于 images.edit 接口实现，通过提示词引导模型生成风格相似的变体")
    uploaded_var = st.file_uploader("上传参考图片 (PNG/JPG)",
                                    type=["png", "jpg", "jpeg"], key="var_img")
    var_prompt = st.text_input(
        "变体提示词（可选，留空则使用默认）",
        placeholder="例如：生成一张风格相似但构图略有不同的变体",
        key="var_prompt"
    )
    size_var = size_selector_component("输出尺寸", "size_var")
    n_var = st.number_input("变体数量", min_value=1, max_value=4, value=1, key="n_var")

    if st.button("生成变体", type="primary", key="var_btn"):
        if not uploaded_var:
            st.warning("请上传一张参考图片。")
        else:
            with st.spinner("正在调用第三方 API 生成变体..."):
                try:
                    base_img = Image.open(uploaded_var).convert("RGBA")
                    img_buf = BytesIO()
                    base_img.save(img_buf, format="PNG")
                    img_buf.name = "image.png"
                    img_buf.seek(0)

                    prompt_text = var_prompt.strip() if var_prompt.strip() else \
                        "Generate a creative variation of this image. Keep the same subject and overall style, but introduce subtle differences in composition, lighting, or details."

                    all_images = []
                    response = handle_api_call_with_retry(
                        client.images.edit,
                        model=model_name,
                        image=img_buf,
                        prompt=prompt_text,
                        size=size_var,
                        n=n_var,
                        response_format="b64_json"
                    )
                    for img_obj in response.data:
                        all_images.append(base64.b64decode(img_obj.b64_json))

                    while len(all_images) < n_var:
                        remaining = n_var - len(all_images)
                        st.info(f"变体生成返回 {len(all_images)} 张，补全剩余 {remaining} 张...")
                        img_buf.seek(0)
                        extra = handle_api_call_with_retry(
                            client.images.edit,
                            model=model_name,
                            image=img_buf,
                            prompt=prompt_text,
                            size=size_var,
                            n=1,
                            response_format="b64_json"
                        )
                        if not extra.data or not extra.data[0].b64_json:
                            st.warning("补齐请求未返回变体，终止生成。")
                            break
                        all_images.append(base64.b64decode(extra.data[0].b64_json))

                    if all_images:
                        cols = st.columns(len(all_images))
                        for idx, img_data in enumerate(all_images):
                            img_out = Image.open(BytesIO(img_data))
                            with cols[idx]:
                                st.image(img_out, caption=f"变体 {idx+1}", use_container_width=True)
                                buf = image_to_bytes(img_out)
                                st.download_button(f"下载变体 {idx+1}", data=buf,
                                                   file_name=f"variation_{idx+1}.png", mime="image/png")
                            save_to_history(
                                image_bytes=img_data,
                                prompt=f"(变体生成) {prompt_text}",
                                source="图像变体",
                                size=size_var
                            )
                        # PSD 分层下载（参考图 + 所有变体）
                        pil_images = [base_img] + [Image.open(BytesIO(d)) for d in all_images]
                        layer_names = ["Reference"] + [f"Variation {i+1}" for i in range(len(all_images))]
                        psd_buf = create_psd_bytes(pil_images, layer_names)
                        st.download_button(
                            "📥 下载PSD（原图+变体分层）",
                            data=psd_buf,
                            file_name="variation_layers.psd",
                            mime="application/octet-stream",
                            key="psd_var"
                        )
                        if len(all_images) < n_var:
                            st.warning(f"最终仅生成 {len(all_images)} 张变体，未达到设定数量 {n_var}。")
                    else:
                        st.error("未生成任何变体。")
                except APIStatusError as e:
                    show_api_error(e)
                except (APITimeoutError, APIConnectionError) as e:
                    st.error(f"🌐 网络连接错误：{e}")
                except Exception as e:
                    st.error(f"变体生成失败: {e}")

# ---------- Tab6: 历史记录 ----------
with tab6:
    st.subheader("📋 生成历史记录")
    if not st.session_state.history:
        st.info("暂无生成记录，开始生成图片后会自动保存到这里。")
    else:
        # 按时间倒序显示
        for i, record in enumerate(reversed(st.session_state.history)):
            with st.expander(f"{record['timestamp']} - {record['source']} - {record['prompt'][:50]}...", expanded=False):
                col1, col2 = st.columns([1, 3])
                with col1:
                    # 从本地路径加载图片
                    if os.path.exists(record["image_path"]):
                        st.image(Image.open(record["image_path"]), use_container_width=True)
                    else:
                        st.warning("图片文件丢失")
                with col2:
                    st.markdown(f"**来源**: {record['source']}")
                    st.markdown(f"**提示词**: {record['prompt']}")
                    st.markdown(f"**尺寸**: {record['size']}")
                    st.markdown(f"**时间**: {record['timestamp']}")
                    # 下载按钮
                    if os.path.exists(record["image_path"]):
                        with open(record["image_path"], "rb") as f:
                            file_bytes = f.read()
                        buf = BytesIO(file_bytes)
                        st.download_button(
                            label="下载图片",
                            data=buf,
                            file_name=os.path.basename(record["image_path"]),
                            mime="image/png",
                            key=f"down_{i}"
                        )
                    else:
                        st.error("无法下载，图片文件丢失")
                    # 基于历史图片的操作按钮
                    col_act1, col_act2 = st.columns(2)
                    with col_act1:
                        if st.button("🔄 生成变体", key=f"var_{i}"):
                            # 将图片路径存入 session_state，用于变体选项卡预载
                            st.session_state["preload_var_path"] = record["image_path"]
                            st.success("图片已载入变体选项卡，请前往「图像变体」操作。")
                    with col_act2:
                        if st.button("✏️ 用于编辑", key=f"edit_{i}"):
                            st.session_state["preload_edit_path"] = record["image_path"]
                            st.success("图片已预载入编辑选项卡，请前往「图像编辑」上传遮罩图。")
        # 清空历史记录按钮
        if st.button("清空全部历史", type="secondary"):
            st.session_state.history = []
            save_history_to_file([])  # 清空本地历史文件
            st.rerun()

# ===================== 处理从历史记录跳转的预载逻辑 =====================
# 编辑预载
if "preload_edit_path" in st.session_state and st.session_state.preload_edit_path:
    with tab4:
        if os.path.exists(st.session_state.preload_edit_path):
            st.info("📌 已从历史记录预载图片，请上传遮罩图完成编辑。")
            st.image(Image.open(st.session_state.preload_edit_path), caption="预载原图", use_container_width=True)
        else:
            st.warning("预载图片文件丢失，请重新选择。")
        if st.button("清除预载图片", key="clear_edit"):
            del st.session_state.preload_edit_path
            st.rerun()

# 变体预载
if "preload_var_path" in st.session_state and st.session_state.preload_var_path:
    with tab5:
        if os.path.exists(st.session_state.preload_var_path):
            st.info("📌 已从历史记录预载图片，如需生成变体，请使用「图像变体」选项卡中的上传控件（手动上传）。")
            st.image(Image.open(st.session_state.preload_var_path), caption="预载图片", use_container_width=True)
        else:
            st.warning("预载图片文件丢失，请重新选择。")
        if st.button("清除预载图片", key="clear_var"):
            del st.session_state.preload_var_path
            st.rerun()

# ===================== 侧边栏提示 =====================
st.sidebar.markdown("---")
st.sidebar.info(
    "**使用说明**\n"
    "- 请先填写第三方服务商提供的 **API Base URL** 和 **API Key**，并点击 **保存配置**。\n"
    "- 模型名称默认为 `gpt-image-2`，可按需修改。\n"
    "- 遇到 `502 Bad Gateway` 等临时性错误时，程序会自动重试（可在保存配置中调整）。\n"
    "- 生成多张图片时，若 API 一次未返回足量，将自动补全。\n"
    "- **历史记录**：所有生成的图片会自动保存到 `image/` 文件夹，记录保存在 `history.json`，重启后仍可查看。\n"
    "- 图片支持常用比例（4:3, 16:9 等）及自定义尺寸。\n"
    "- 图像编辑与变体功能需要第三方服务支持对应端点，否则会报错。"
)
st.sidebar.caption("本地化增强版 v3.1：新增历史记录持久化，告别重启丢失")

# ===================== 友情链接 =====================
st.sidebar.markdown("---")
st.sidebar.markdown(
    "**🔗 友情链接**\n"
    "- [XJB Token](https://xjbtoken.site/)\n"
    "- [Sub Tisoz](https://sub.tisoz.com/)"
)