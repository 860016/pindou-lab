/**
 * ai-hunyuan — CloudBase Event 云函数
 *
 * 作用：作为「云开发服务端 SDK」代理调用混元大模型，合规抵扣
 * 「小程序成长计划」赠送的 10 亿 Token / 10 万张生图免费额度。
 * 直接 HTTP 调用不抵扣免费包，故统一从本云函数内用 @cloudbase/node-sdk 发起。
 *
 * Event 云函数运行时由平台自动注入临时凭证（TENCENTCLOUD_SECRETID 等），
 * init({ env }) 无需显式密钥。Python 侧（CloudRun）通过 InvokeFunction 调用本函数。
 *
 * event.action:
 *   - "chat"   : 文本生成。入参 { action:"chat", prompt, model? } 返回 { text, usage }
 *   - "redraw" : 图生图重绘。入参 { action:"redraw", prompt, image_b64, model? }
 *                返回 { image_b64, usage }（图片为 PNG base64）
 *   - "ping"   : 连通性自检，返回 { ok:true, models:[...] }
 */
const tcb = require('@cloudbase/node-sdk');

const ENV = process.env.TCB_ENV || '';
// 免费包覆盖的文本模型（hy4-preview 2026-12-07 下线，统一用 hy4）
const CHAT_MODEL = process.env.AI_CHAT_MODEL || 'hy4';
// 图生图模型：hy-image-v3.5-preview 用新版 messages 协议，抵扣赠送生图额度
const IMAGE_MODEL = process.env.AI_IMAGE_MODEL || 'hy-image-v3.5-preview';

let _app;
function app() {
  if (!_app) _app = tcb.init({ env: ENV, timeout: 300000 });
  return _app;
}

exports.main = async (event = {}) => {
  const action = event.action || 'ping';
  const ai = app().ai();

  try {
    if (action === 'ping') {
      return { ok: true, env: ENV, chatModel: CHAT_MODEL, imageModel: IMAGE_MODEL };
    }

    if (action === 'chat') {
      const model = ai.createModel('cloudbase');
      const res = await model.generateText({
        model: event.model || CHAT_MODEL,
        messages: [{ role: 'user', content: String(event.prompt || '你好') }],
      });
      return { ok: true, text: res.text, usage: res.usage || null };
    }

    if (action === 'redraw') {
      if (!event.image_b64) throw new Error('缺少 image_b64');
      const dataUrl = 'data:image/png;base64,' + String(event.image_b64);
      const imageModel = ai.createImageModel('cloudbase');
      const res = await imageModel.generateImage({
        model: event.model || IMAGE_MODEL,
        messages: [
          {
            role: 'user',
            content: [
              { type: 'text', text: String(event.prompt || '') },
              { type: 'image_url', image_url: { url: dataUrl } },
            ],
          },
        ],
        // 图生图参考图面积上限，控制入图体积与耗时
        resize_max_pixels: 1048576,
      });

      const img = res.choices?.[0]?.delta?.image;
      if (!img || !img.url) {
        throw new Error('生图未返回图片 URL: ' + JSON.stringify(res.error || res).slice(0, 300));
      }
      // 下载生成的图片（URL 仅 12 小时有效），转 base64 回传 Python
      const axios = require('axios');
      const resp = await axios.get(img.url, { responseType: 'arraybuffer', timeout: 120000 });
      return {
        ok: true,
        image_b64: Buffer.from(resp.data).toString('base64'),
        width: img.width,
        height: img.height,
        usage: res.usage || null,
      };
    }

    return { ok: false, error: 'unknown action: ' + action };
  } catch (err) {
    return {
      ok: false,
      error: String((err && err.message) || err),
      code: err && err.code,
    };
  }
};
