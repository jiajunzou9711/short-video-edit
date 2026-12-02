# 每日口播视频工作流

入口：聊天中给视频路径，可附 PDF 路径。agent 执行 ASR、源文校对、剪停顿、字幕烧录、视频帧标题封面和平台文案，在视频号发表页填好文字，最后在文件管理器中显示成片（macOS 用 `open -R`）；视频由用户检查后自己上传。

发布边界（2026-11-16 起）：agent 不上传视频和封面。视频号在发表页填好短标题和视频描述后停下；小红书网页发布页上传视频前不显示文字框，所以只在对话中给出标题、简介和话题。不点击发表、不保存草稿、不关联活动。终点是在文件管理器中显示成片。具体见下文“交付与清理”。

不是独立无人值守 daemon：字幕校对、文案和实时网页操作由当前 agent 完成；脚本负责可重复的媒体处理。不需要额外 LLM API key。

本 skill 使用相对目录：`scripts/` 存放媒体处理与清理脚本。执行时将 `<skill-dir>` 替换为安装目录，输出目录位于当前工作区。所有 `<venv-python>` 使用安装器返回的虚拟环境 Python 绝对路径。

## 执行

```sh
<venv-python> <skill-dir>/scripts/pipeline.py prepare /绝对路径/video.MOV output/daily-video/本期名
# Agent 核对转写和原文，提供标题选项，等用户确认封面和发布标题后写 editorial.json
# HDR输入须先按下文“HDR成片转换”准备实际渲染输入；render尚未自动处理HDR
<venv-python> <skill-dir>/scripts/pipeline.py captions output/daily-video/本期名   # 单行字幕草稿，校对后写入 editorial.json
<venv-python> <skill-dir>/scripts/pipeline.py preview output/daily-video/本期名    # 秒级预检图；改稿后重跑，直到无修改
<venv-python> <skill-dir>/scripts/pipeline.py render output/daily-video/本期名     # 只认最新 preview 的 editorial 哈希
<venv-python> <skill-dir>/scripts/pipeline.py check output/daily-video/本期名
```

依赖：Python 3.10+/Pillow、FFmpeg/ffprobe；PDF 提取可使用 pdftotext。HDR 封面与成片的原生 SDR 导出另需 macOS 15及以上、可运行 Swift 的开发工具链（AVFoundation/AppKit）以及 Pillow 的 ImageCms 色彩管理支持；操作见“封面表情与色彩”。ASR 使用豆包语音录音文件识别极速版接口，凭据配置见 [ASR_SETUP.md](ASR_SETUP.md)，可用 VOLC_RESOURCE_ID 覆盖资源配置。凭据由使用者自行配置，不能把真实凭据、请求转写或输入媒体提交到仓库。

## editorial.json

所有 caption 和 cut 使用**原视频秒数**，输出字幕由脚本统一映射至剪后时间。caption 不得与删除区间相交。文字和时间由 agent 基于词时间戳校对后填写，不是 ASR 自动结果直接发布。

```json
{
  "reviewed": true,
  "source_evidence": [{"pdf": "/原始文章.pdf", "pages": [12, 13], "checked": "人名、术语与数字"}],
  "review_notes": ["实际更正与仍存在的不确定项"],
  "cuts": [[5.2, 6.3]],
  "captions": [{"start": 0.3, "end": 2.1, "text": "本期实际口播内容", "en": "English translation of this line"}],
  "cover_title": "主题（白）\n看点（黄）",
  "title_approval": {
    "cover_title": "主题（白）\n看点（黄）",
    "platform_titles": {"xiaohongshu": "发布标题", "wechat_channels": "发布标题"}
  },
  "cover_time": 1.0,
  "cover_frame": "work/native-8.png",
  "cover_y_fraction": 0.64,
  "cover_crop_y": 0,
  "annotation_y_fraction": 0.50,
  "caption_y_fraction": 0.70,
  "annotation_scale": 1.0,
  "annotations": [{"start": 38.37, "end": 50.37, "title": "深度学习", "english": "Deep learning", "spoken": "深度学习", "text": "深度学习利用多层神经网络学习数据特征，通过训练调整连接权重，完成预测等任务。", "en_text": "Deep learning uses multilayer neural networks to learn data features.", "checked_sources": ["https://doi.org/10.1038/nature14539"]}],
  "platforms": {
    "xiaohongshu": {"title": "发布标题", "description": "正文", "tags": ["科普知识"]},
    "wechat_channels": {"title": "发布标题", "description": "正文", "tags": ["科普"]}
  }
}
```

只有在用户选定或直接给出最终标题后，才记录 `title_approval`。它保存用户确认的封面措辞和各平台标题，`render` 和 `cover` 会拒绝缺失或与当前标题不一致的记录。改动文案须重新取得确认。平台上传前再次核对正式封面、发布文案和确认记录。历史期次需要重渲染或重做封面时，按相同规则记录已确认标题。

`render`先生成并校验全部字幕/解释框叠加帧与封面（布局冲突在编码前报错），再分段编码（见“分段渲染”）生成video.mp4，另生成cover.jpg、subtitles.srt、publish.json和含editorial.json哈希的render-check.json；`check`生成qa-check.json和work/qa-contact-sheet.jpg；平台文案直接写在交付对话中，不生成 txt。editorial.json、源文校对说明及最终publish-status.json由agent完成；source.json及ASR/候选剪切文件由prepare生成：pause-candidates.json列出字级≥0.9秒停顿及声学静音重叠秒数，suggested-cuts.json只含声学确认的剪切。render首次初始化的发布状态是占位状态（`fields_pending`），须在页面核对后更新。仅重渲染本地文件时也要修正旧状态；替换或重命名最终视频后，更新publish.json的路径，质检hash与交付链接必须对应同一份实际文件。

中英双语（2026-11-29 起默认）：caption 的 `en` 是该句英文，画在中文下方一行，字号为中文的60%；英文折行、整块超出画面底部均报错，放不下就拆分该条字幕。解释框的 `en_text` 是英文正文，画在中文正文下方（灰色、小一号），超过4行报错。两个字段都可省略，省略即单语。preview 额外抽英文最宽的3条字幕。横屏双语已验收参数（2026-11-29，3840×2160 居中人像）：解释框放左侧 x 0.02、宽 0.37、y 0.12、scale 0.62，中文正文约3行、英文≤4行；字幕 y 0.835、scale 0.85；每卡约14秒。英文为 agent 翻译，交付时注明未经母语者校对。

自绘动画（2026-11-30 试用，可选，用户要求时才做）：`"graphic": {"start": 原视频秒, "end": 原视频秒, "frames": "work/graphic"}`，每期至多一处，用于文字和解释框都难以讲清的过程或机制。帧为 30 fps 的 `0000.png…` RGBA，全部由本期代码绘制，不用网上素材；与原片同尺寸即全屏切出（字幕保留在上层），较小则按 `x_fraction`/`y_fraction` 画中画且不得压字幕。脚本检查帧数与时长、不跨剪切、不与解释框重叠；preview 和 check 会抽查动画帧及其前后画面。动画内标明示意图。

音频降噪（2026-12-02 首用）：`"audio_filter": "<FFmpeg 音频滤镜链>"` 作用于拼接后的整条音轨，只影响最后的音频编码，不会使视频分段缓存。先在开头空白段测噪声频谱（风扇常为 70–150 Hz 的单频线）再定参数；2026-12-02 期用高通 85 Hz、在 93.8/100/105/152 Hz 各加 4 Hz 宽陷波，再 `afftdn=nr=20:nf=-35`：空白段噪声 RMS 由 −42.3 降到 −51.1 dB，口播段 RMS 降约 1.1 dB。电平数字不能代替试听，交付前给用户 A/B 片段并如实写明是否已审听。

横屏可选布局（2026-11-19 首用）：`annotation_x_fraction`/`annotation_width_fraction` 把解释框放到人物一侧（默认0.04/0.92即全宽）；`cover_font_px` 设横屏封面字号（不低于100px），用于脸偏低、112px底板会压到嘴时。2026-11-19 期取值：解释框 x 0.02、宽 0.36、y 0.20、scale 0.75，字幕 y 0.87、scale 0.85，封面 100px、y 0.69。

封面独立文件，由用户上传时选用，不插入视频开头。work/存放制作缓存与检查帧；用户上传完成并回来说“清理”后，连同成品及所有记录删除。

## 制作参数

- 字幕、cuts及annotations均使用原视频秒数，由render统一映射。每期检测长停顿：约1秒以上作为候选，与声学静音和ASR无口播区间交叉核对，按上下文决定剪除，两侧通常各留0.2秒；保留呼吸与强调，不能截词。
- 解释框按 skill「解释框规则」编写。普通解释框提供口播未说清的具体信息。`spoken` 引用对应字幕里的原词，`checked_sources` 记录核查来源。正文默认约30–40字、1–2句，按实际字体优先排两行。
- 事实核查是标记 `reviewed: true` 前的必做步骤。只有口播明确说错且有一手证据时，才在该处叠加标题以「更正｜」开头的文字框。近似值、补充条件或未听实的转写疑点使用普通说明或省略；同一错误不重复贴框。正式英文术语的解释框用 `english` 字段给出原名和常用缩写，普通中文词不强制翻译。正文直接给出正确事实及适用范围。在 `review_notes` 记录时间、原话及更正依据。交付前抽看对应成片画面，核对标题、正文、出现时点和字幕间距。`audit_annotations` 检查字幕锚点及填充用语，事实判断由编辑核对。
- 1080×1920竖屏已验收模板：`annotation_scale: 1.0`，正文字号45px，两行35–38字；`annotation_y_fraction: 0.50`、`caption_y_fraction: 0.70`，每卡约10–12秒。长英文自动另起一行，整卡高度需重新核算。脚本未配置时的默认值仍为0.54/0.69，模板参数须显式写入editorial.json，不代表代码默认值已修改。render只会拒绝正文超过四行；两行是编辑验收目标，不能用“未报错”替代文案和视觉检查。
- 胸前布局允许轻微遮到下巴，避免遮住眼睛、嘴部或大面积脸部。不能为避开下巴缩小文字，或把卡片搬到头顶与平台图标争位；先精简正文、调整断行，再在胸前微调位置。竖屏底部25%是平台UI区；解释框不能与字幕相压，不能溢出或相互重叠。以正常手机尺寸检查清晰度、脸部和字幕间隔。
- 当前实现：`annotation_scale` 默认1.0，控制解释框字号和尺寸；背景透明度仍在 `pipeline.py` 的 `draw_overlay` 中固定为alpha 210/255（约82%不透明），尚无 `editorial.json` 配置项。后续调整背景透明度需要修改渲染样式并重新检查成片，不能仅填写一个未实现的参数就声称已生效。
- 两平台共用一个cover.jpg（视频共用规则及例外见“视频号压缩版”）。`compose_cover`按封面帧方向出图：竖屏原片1080×1440（3:4），横屏原片1440×1080（4:3，小红书对横屏视频按4:3显示封面）。标题在胸前：最多两行（第一行白色主题、第二行黄色看点），约每行7字，再长报错要求缩短；深色半透明圆角底板水平居中，宽度随标题，底板下沿不超过0.95。允许轻遮下巴，不遮眼睛和嘴。
  - 竖屏：Hiragino Sans GB W6（索引2），默认132px、放不下缩到112px；`cover_y_fraction`为底板上沿（默认0.64）；`cover_crop_y`为3:4裁切的纵向位置（0取顶部、0.5取中间），近距离自拍脸偏低时用0.5。render另存work/cover-small.jpg（270×360）。
  - 横屏：Hiragino Sans GB W6（索引2），默认112px、最小100px，文字宽度限制在正中3:4区域内（视频号横屏裁切方式未核实）；`cover_y_fraction`默认0.66。render另存work/cover-small.jpg（360×270）和work/cover-center-3x4.jpg（中间3:4裁切预览）。

渲染会通过 `fontTools` 按实际字体及字重检查字幕、解释框与封面的字符覆盖；缺字会在编码前报错，避免 Pillow 静默输出方框。科学上下标可改为准确的普通字符写法（如 `5-HT2A`），或使用已验证覆盖该字符的字体；字符覆盖通过后仍要检查实际成片。

## 封面表情与色彩

封面单独检查两项：

- **表情**：从多个候选帧选择自然瞬间，优先正视镜头、眼睛睁开、嘴部平稳；排除眨眼、口播中扭曲嘴形、夸张手势、运动模糊。不要只按默认 `cover_time` 或第一帧交付。看原尺寸，也看实际平台小图，检查标题和播放按钮是否遮挡人物。
- **色彩**：与原片在正常支持HDR的播放器中播放时对照肤色、衣服和背景，排除发白、发灰、过曝和异常偏色。不加美颜、滤镜或审美调色；不能拿另一张同样错误解码的抽帧作为原片色彩基准。平台“封面质量通过”不替代人工检查。

已验证的 macOS HDR 封面操作：`AVAssetImageGenerator` 设置 `appliesPreferredTrackTransform = true`、精确帧时间容差为零，macOS 15及以上使用 `dynamicRangePolicy = .forceSDR`，通过 `NSBitmapImageRep` 导出保留ICC的PNG。以下一次性代码存放在本期 `work/`，输出也放本期目录；不要依赖已清理期次的脚本或图片：

```swift
import Foundation
import AVFoundation
import AppKit
// swift extract.swift <原视频绝对路径> <输出PNG绝对路径> <原视频秒数>
let asset = AVURLAsset(url: URL(fileURLWithPath: CommandLine.arguments[1]))
let generator = AVAssetImageGenerator(asset: asset)
generator.appliesPreferredTrackTransform = true
generator.requestedTimeToleranceBefore = .zero
generator.requestedTimeToleranceAfter = .zero
if #available(macOS 15.0, *) { generator.dynamicRangePolicy = .forceSDR }
let time = CMTime(seconds: Double(CommandLine.arguments[3])!, preferredTimescale: 600)
let image = try generator.copyCGImage(at: time, actualTime: nil)
let png = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:])!
try png.write(to: URL(fileURLWithPath: CommandLine.arguments[2]))
```

该PNG可能使用Display P3等ICC。放在本期work内，写入 `cover_frame`（render前）或运行 `pipeline.py cover <本期目录> --frame work/xxx.png`（render后只换封面）：脚本按源 `icc_profile` 用 `ImageCms.profileToProfile` 转到sRGB，按帧方向裁成1080×1440或1440×1080、加胸前标题，保存JPEG时嵌入sRGB ICC。不要另写合成脚本，也不要丢弃ICC后把原有RGB数值当成sRGB。若没有ICC或原生导出不可用，先确认源色彩空间，使用可正确处理HLG/PQ的等效色彩管理工具，再与原片对照；不能靠手动调整亮度、对比度或饱和度猜回颜色。

未设置 `cover_frame` 时 `make_cover` 使用普通FFmpeg抽帧，HDR原片下不能视为封面已经正确转换。未修改视频及字幕时，可在render/check后用 `cover` 子命令单独替换封面，无需重编码整段视频：保留旧版为本期work中的过期稿，将验收通过的新版同步到共用 `cover.jpg`，更新封面路径/hash及检查记录；视频hash和音频检查结论保持实际状态。若修改了 `editorial.json`，仍按原有规则重新render/check。重新运行render会按editorial.json重建封面；只用 `--frame` 临时替换过的，需把该帧写入 `cover_frame` 后再render，并重新核对。

替换封面后核对新版 `cover.jpg` 和小图使用的确为新帧、色彩正常、文字清晰。两平台继续共用同一张 `cover.jpg`，不改动原片色调。

## 预检优先（2026-11-27 定）

整片编码（4K约10分钟片长需十几分钟）是唯一的长步骤，所有能在编码前发现的问题都在 preview 里解决：解释框审核、溢出/遮挡、字幕或解释框末行只剩1–2个字、英文行折行均直接报错；预检图覆盖每张解释框、最宽的3条字幕和封面小图。render 要求 `work/preview-check.json` 的 editorial 哈希与当前一致。render 与 check 放后台运行，期间并行完成视频号填写。pipeline 收到 SIGTERM/SIGHUP 时会结束子 ffmpeg，不留孤儿编码进程。

### 分段渲染（2026-11-30 起）

render 把剪后时间轴按30秒分段编码，缓存在 `work/chunks/`，最后无损拼接视频并单独编码音轨。每段的缓存键包含原片、剪切、叠加层像素、动画帧和编码参数；改字幕或解释框后重新 preview、render，只重编改动所在的段。改 cuts 会移动其后的时间轴，后面的段都要重编，所以 cuts 须在首次渲染前定稿。4K 8分35秒实测：全片约8分钟（按单段28秒推算，整片实测为3段并行时的13分钟，已改回单段依次编码），改一个解释框后重渲染约1分钟。中断后已完成的段保留。数字与负号、括号、区间号、百分号由 wrap 保持在同一行。

首次 render 前把预检图按可读尺寸逐张看完解释框（含英文），改文案后重看改动的那张，再开始编码。

## 成片检查与日常用量

`pipeline.py check <本期目录>`完整解码、核对时长和音轨存在性，并抽取开头/中段/结尾、每个解释框及每处剪切前后画面，生成拼图及带最终视频hash的qa-check.json。必须查看拼图和封面；疑点或文字过小时再看原尺寸帧/短片段。音轨存在不等于审听通过，技术检查不等于视觉通过。只在文件未改变时复用检查结果/hash；editorial.json在render后变化时check直接拒绝。

### 首帧色彩与模板边界

视频、首帧与封面不套风格模板，不使用滤镜、美颜或审美调色；封面仅使用自然原片帧及既定标题，平台推荐模板和滤镜不应用。必要HDR/SDR兼容转换以保持原片正常播放的显示效果为目标。

现有`check`从0.5秒开始抽查，首帧检查尚未自动化。交付前单独检查0秒/首个可解码帧、0.1秒、0.5秒和1秒及开头短片段，对照原片正常播放的肤色、衣服和背景。平台预览由用户上传时查看。色彩标签与完整解码通过不能证明显示颜色一致，封面正常也不能代替成片检查。偏色原因未定位时如实记录，不把转换或平台预览等可能环节写成已确认原因。

### HDR成片转换

`pipeline.py`仍未自动执行HDR→SDR色调映射；本机FFmpeg无zscale/libplacebo，直接渲染HLG/PQ原片可能得到带HDR标记的8-bit成片，实际平台播放可能明显偏亮。封面的forceSDR抽帧不能代替成片转换，也不能靠手调亮度或仅改色彩标签补救。

已验证的macOS方法是先用AVFoundation将原片转为Rec.709 SDR，再合成字幕和解释框。`AVMutableVideoComposition(propertiesOf: asset)`保留原画幅与方向，将`colorPrimaries`、`colorTransferFunction`、`colorYCbCrMatrix`分别设为`AVVideoColorPrimaries_ITU_R_709_2`、`AVVideoTransferFunction_ITU_R_709_2`、`AVVideoYCbCrMatrix_ITU_R_709_2`，交给H.264的`AVAssetExportSession`导出MP4。完整操作依据[Apple HDR视频技术说明](https://developer.apple.com/av-foundation/Incorporating-HDR-video-with-Dolby-Vision-into-your-apps.pdf)。导出后核对方向、时长、音轨及bt709三项标记，再与原片正常播放的肤色、衣服和背景作视觉对照。2026-10-29 IMG_6985：导出文件第0帧明显偏白、第1帧起正常；逐帧核对开头几帧，开头静音的剪切从0秒起即可去掉该帧。

转换本身尚未集成进主脚本；导出后在editorial.json写 `"render_input": "work/sdr.mp4"`，render即以它为画面与音频输入；导出脚本和SDR中间文件放在本期work内，不依赖将被清理的旧期文件。`source.json`始终保留原始视频路径、时长和SHA-256，不能为使用SDR中间文件而改写原视频的清理身份。记录实际渲染输入及转换方法；如果最终文件经过转换、替换或重命名，更新publish.json并对实际交付文件重新check。更换封面时继续采用独立的原生forceSDR与ICC流程。

日常按skill执行，需要字段时读schema、遇故障才读对应段落，不重复读取历史、脚本或全部ASR JSON。完整转写、相关文章、科学核查与疑点审听仍保留；只按需读取字级时间戳片段。长日志写work/，工具返回摘要。

先统一校对再渲染/交付，修改或缺陷只重查受影响部分，视频变化后重新完整解码。网页填写后检查一次结果，不密集读取相同页面。代码不变时不重复开发回归测试，每条成片质量检查仍执行。

## 成片分辨率

以原片旋转后的像素宽高为准，中间转码、色彩转换和成片默认都保留这个尺寸。1080×1920 是竖屏排版示例。大文件遇到实际交付限制时，先向用户说明原片大小、限制和拟议尺寸。用户明确同意后，在该期 editorial.json 写入对应尺寸，例如 `"resolution_approval": {"source": [2160, 3840], "target": [1080, 1920]}`。随后提供指定尺寸的 `render_input`。渲染会核对输入与输出尺寸，check 会在 qa-check.json 记录原片和成片分辨率。

## 交付与清理

制作小红书文案时，默认在简介末尾、正式话题前加入「论文链接」。只按出现顺序列出本期文章提到、能核实的论文，每项用短标签加完整 HTTPS 网址，优先使用 DOI、期刊原文或作者机构的公开全文。去重，逐条核对题名与对应论述。正文明确提到某项研究且能可靠确认对应论文时，标成「对应研究」。视频号描述使用同一内容，按描述框的实际显示调整换行，填完截图核对网址完整。若受字数限制，优先压缩摘要并保留本期直接依据，交付时说明。只需改简介时，直接更新对话中的文案和视频号页面。

视频号短标题即 `platforms.wechat_channels.title`。视频号助手发表页实测（2026-11-16）：6–16字；符号仅支持书名号、引号、冒号、加号、问号、百分号、摄氏度，逗号用空格代替。`render` 会校验，不合规直接报错。

### 平台规格与现行编码（2026-11-16 核对）

- 视频号助手发表页：分辨率建议 1080p 及以上（未写上限），H.264/H.265，码率建议 10 Mbps 以内，帧率 60 fps 以内。小红书网页发布页：4 小时、20 GB 以内，「超过 1080P 的视频用网页端上传画质更清晰」，未写帧率和码率。
- 实测：原片 3840×2160、30 fps；成片 4K、`crf 20`（约 24 Mbps）、脚本固定 `fps=30`。小红书页面显示 4K；视频号助手网页预览加载的是 1920×1080，手机端未核实。
- 用户决定保持现状：录制和交付原片不降码率；成片一份 4K `crf 20`、30 fps，两平台共用。10 Mbps 是建议值，超出后前几期仍正常发表。

### 视频号压缩版（仅手机端上传且成片超过 1.8 GB）

电脑端视频号助手发表页写明「支持上传 8 小时以内、不超过20GB 的视频」（2026-11-16 登录后读取），3–15 分钟口播成片远低于此。小红书 2026-04 起支持 4K 观看，所以默认两平台共用原分辨率 `video.mp4`，不生成压缩版。视频号帮助中心对手机端发表的单文件上限为 2 GB（据第三方 2026-09 转述，原文未能直接读取）。只有用户说明本期改用手机上传、且 `video.mp4` 大于 1.8 GB（留余量）时，才另给视频号出 `video-wechat-channels.mp4`：保留原片分辨率、帧率和音轨，只降视频码率，用两遍 x264 把文件压到 1.8 GB 以内。小红书仍上传 `video.mp4`。

```bash
IN=video.mp4; OUT=video-wechat-channels.mp4; LIMIT=1800000000
DUR=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$IN")
AK=$(ffprobe -v error -select_streams a:0 -show_entries stream=bit_rate -of csv=p=0 "$IN")
VK=$(python3 -c "print(int($LIMIT*8/$DUR/1000*0.97 - $AK/1000))")
ffmpeg -v error -y -i "$IN" -c:v libx264 -preset medium -b:v ${VK}k -pass 1 -passlogfile work/ch2pass -an -f null /dev/null
ffmpeg -v error -y -i "$IN" -c:v libx264 -preset medium -b:v ${VK}k -pass 2 -passlogfile work/ch2pass -pix_fmt yuv420p \
  -color_primaries bt709 -color_trc bt709 -colorspace bt709 -c:a copy -movflags +faststart "$OUT"
```

色彩标签须与 `video.mp4` 一致（上例按 SDR bt709 成片写）。生成后核对：文件小于 1.8 GB；宽高、时长、音轨与 `video.mp4` 一致；按“首帧色彩与模板边界”对照首帧和开头短片段；在拼图里抽看中段和结尾，确认没有明显块状失真。publish-status.json 的视频号条目记录这份文件的路径和 SHA-256，视频号发布文案与交付链接指向它。电脑端上传或不超过 1.8 GB 时不生成。这一步只降码率，不改分辨率，因此不需要 `resolution_approval`。

publish-status.json：两平台记 `video_upload: user`；视频号记 `fields_filled`，含短标题、描述和页面截图路径；小红书记 `copy_given`，含对话中给出的标题、简介和话题。用户回来说已上传之前，不写成已上传或已发布。

交付回复依次包含：①小红书标题、简介和建议话题，直接写在对话中、便于复制；②视频号短标题和描述已填好的说明及截图，该标签页保留给用户上传视频；③在文件管理器中显示 publish.json 中的最终MP4（macOS 用 `open -R <绝对路径>`），并附该文件和 `cover.jpg` 的链接。到此停止。必须提醒：“两边上传发布成功后，回来告诉我‘清理’，我会删除本期全部本地生成产物和原视频。”此时不执行自动清理。

用户之后说“清理”即确认两平台上传成功并要求删除本期产物及对应原视频（若明确有平台没成功，则保留）。脚本按source.json记录的路径与SHA-256核对原视频后与本期目录一并删除；哈希不符则全部不删。明确要求保留原视频时去掉 `--delete-original`：

```sh
<venv-python> <skill-dir>/scripts/finalize.py output/daily-video/本期名 --purge --uploads-confirmed --delete-original
<venv-python> <skill-dir>/scripts/finalize.py output/daily-video/本期名 --purge --uploads-confirmed --delete-original --apply
```

删除整个本期输出目录，包含最终视频、全部封面、字幕、文案、缓存、工作文件及全部记录；不留本地备份。检查目录已不存在。验证对应原视频已删除；保留原PDF、凭据、skill、流程代码和无关资料，平台作品不动。原视频删除必须依据source.json准确路径及内容核对，不使用通配符。工作流和skill不随单期清理删除。脚本拒绝范围外目录和包含原片/PDF的目录。

旧模式（无--purge）仅删中间文件，保留成品；不满足当前“全部产物清除”要求，新流程交付阶段不调用其--apply。

## 验证命令

```sh
python3 -m unittest discover -s tests -v
```

媒体测试验证合成媒体的剪切时间映射、字级停顿候选、字幕/解释框渲染与布局拒绝、解释框缺口播锚点或含免责短语的拒绝、胸前封面位置与超长标题拒绝、横屏4:3封面文字落在正中3:4区域、render后改稿的check拒绝、未预检或预检后改稿的render拒绝、末行孤字与英文折行拒绝、字幕草稿单行且起止落在字级时间戳上；清理测试验证清理必须有上传确认、预览不删除、实际清理完整删除、原视频哈希核对删除及原文件/目录边界保护。测试不调用ASR或上传平台。真实新视频仍须检查疑似剪切、字幕与封面预览。安装测试验证 setup 的本地诊断与凭据处理，不调用真实服务。

## 浏览器操作说明

视频号发表页（2026-11-16 验证）：表单在微前端的 shadow DOM 里，`document.body.innerText` 读不到字段，需遍历 `shadowRoot` 定位；短标题输入框的 placeholder 是「填写短标题有机会获得更多流量」。输入过文字后关闭标签页会弹出「离开网站？」确认，交付时本来就保留该标签页给用户上传。

小红书话题由用户上传时从平台下拉候选中选择（直接粘贴 # 文字不一定成为正式话题），对话中给的是建议词。

## 安装目录与输出边界

脚本不写入 skill 安装目录。通常从媒体工作区运行，使用 `output/daily-video/<本期名>`；清理脚本默认只处理当前工作区该目录的直接子目录。如输出在别处，显式传入 `--output-root <已核对的输出父目录>`。不要仅为绕过边界检查而传入宽泛根目录。

默认字体为 macOS 系统中文字体。其他系统需设置 `DAILY_VIDEO_FONT`、`DAILY_VIDEO_CARD_FONT` 为支持中文的真实字体路径，并重新检查布局。

## 多段输入的边界

`prepare` 接收一个源文件，不会自动合并视频。若任务需要多段，agent 先核对输入顺序、音轨、旋转和编码参数，再在本期范围内拼接，保留全部原件。每个原片路径与 SHA-256 必须单独记录。当前清理脚本只处理 `source.json` 的单个 `path`，不会自动删除多个原片；不能把删除拼接文件说成多个原片已清理。多段清理须先核对全部原片及生成文件的准确路径和哈希，按用户授权的范围处理；有一项不匹配则不开始删除。

## 首次安装和 ASR 配置

从 [安装规程](INSTALL.md) 进入；使用 scripts/setup.py 安装并以返回的 Python 执行处理。配置字段、凭据存储和在线验证见 [ASR_SETUP.md](ASR_SETUP.md)。本地 doctor 检查通过不等同于真实转写服务已验证。
