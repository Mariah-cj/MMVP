# 系列 04 · 日系水彩空镜与柔光粒子氛围

> **适用环节**：Singsing 第一阶段**如何用低成本 FFmpeg 氛围叠层（Bloom 柔光 + 光尘粒子 + 纸纹），把静态手绘分镜做出“千万播放级呼吸感”**。

## 1. 总体特征
- **千万~亿级播放的秘密不是复杂动画，而是“光影空气感”**：`ref_25`（200万赞）、`ref_26`（7753万播放）、`ref_27`（8160万播放）几乎全是 **单张高完成度日系水彩静画 + 极慢呼吸运镜 + 发光粒子 + 柔光辉光（Bloom）**。
- **强烈冷暖情绪对比**：深蓝/暮紫夜空（冷调）叠加地平线粉白晨光、暖金火星或顶部暖金光束（暖调），天然产生“思念与治愈”的戏剧张力——与《我记得》后半段“星空与重逢”完美契合。
- **竖排细明朝体 + 关键词微色点亮**：在星空/暗云负空间中放置细明朝体歌词，对 1~2 个核心情绪字做柔和粉/金微光变色（`ref_26` 的 `愛`），克制却极抓眼球。

## 2. 创作方法
- **地平线高光 Bloom + 满天星尘（`ref_25`）**：海天交界处做强粉白高光溢出，主体人物压在右下 1/3 留出左上方 70% 星河空间，歌词直接悬浮在暗蓝星空区，零遮罩也很清晰。
- **上升暖金火星/光尘粒子（`ref_26`）**：在紫粉厚涂水彩暮云上叠加缓慢斜向飘升的柔焦暖金光尘，瞬间打破静态原画的凝固感。
- **顶光丁达尔光束 + 斜飞光斑（`ref_27`）**：上方打入温暖柔焦光束（类似 `screen` 叠层），配合细碎星尘与低速推镜，单张人物半身插画即可撑满 3 分钟 8160 万播放。

## 3. 对 Singsing 第一阶段的可借鉴思路
- **3 招零显存 FFmpeg 氛围升级（直接落入 `compositor.py` & `assets.py`）**：
  1. **轻量高光柔光 Bloom**：主画幅分路做 `gblur=sigma=18,eq=brightness=-0.12:saturation=1.15`，以 `blend=all_mode=screen:all_opacity=0.14~0.18` 回叠，立刻复现 `ref_25`/`ref_27` 的柔焦发光空气感。
  2. **程序化循环暖金光尘视频**：用 Pillow + NumPy 预渲染 10 秒无缝循环黑底暖金虚化光尘粒子（缓慢斜向上飘动 + 正弦微闪），以 `blend=all_mode=screen:all_opacity=0.30~0.35` 叠在水彩纸纹之下（参考 `ref_26`/`ref_27`）。
  3. **放慢 2.5D 运镜 & 减轻底罩发黑**：Ken Burns 推拉从 `8%` 降到 **`3.5%~4.5%`**，溶解转场拉长到 **`0.85s`**；底部暖棕渐变峰值透明度降到 **`95~100`**，让暮蓝星空镜头的通透度不被死黑压没。

---

## 4. 收录作品与片段截图

| 编号 | 平台 | 作品标题 / 作者 | 热度数据 | 直达链接 |
| :--- | :--- | :--- | :--- | :--- |
| `ref_25` | YouTube | ロクデナシ「ただ声一つ」/ One Voice（Official MV） | 200万赞 · 亿级播放 | [点击观看](https://www.youtube.com/watch?v=5GUaMOpfmr8) |
| `ref_26` | YouTube | ロクデナシ「愛が灯る」/ The Flame of Love（Official MV） | 7753万播放 · 54万赞 | [点击观看](https://www.youtube.com/watch?v=_XeE2aEiPHk) |
| `ref_27` | YouTube | 回る空うさぎ (Orangestar) / ダズビー COVER（DAZBEE） | 8160万播放 · 70万赞 | [点击观看](https://www.youtube.com/watch?v=FNuGB562C2Q) |

### 关键参考截图

**`ref_25a` 亿级爆款构图：右下背影 + 左上星河留白 + 地平线暖白 Bloom**
![ref_25a](ref_25a_youtube_starry_sunrise_bloom_5GUaMOpfmr8.png)

**`ref_25b` 同作竖排发光明朝体歌词：直接融于深蓝星空负空间**
![ref_25b](ref_25b_youtube_vertical_mincho_lyrics_5GUaMOpfmr8.png)

**`ref_26` 7753万播放：紫粉暮云水彩 + 上升暖金火星光尘 + 关键情绪字柔光变色**
![ref_26](ref_26_youtube_twilight_embers_particles__XeE2aEiPHk.png)

**`ref_27` 8160万播放：顶部暖金光束 Bloom + 紫夜斜飞光尘粒子 + 居中水彩人物**
![ref_27](ref_27_youtube_godray_dust_particles_FNuGB562C2Q.png)
