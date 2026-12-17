/**
 * 1K拼豆图纸实验室 —— 云端 API 封装
 *
 * 后端：FastAPI。自行填写已备案的 HTTPS 服务域名。
 * 微信小程序要求 request / uploadFile / downloadFile 合法域名均为已备案 HTTPS 域名，
 * 需在微信公众平台后台把该域名加入这三类合法域名后，真机才能联网。
 */

// 云端服务基址（不带尾斜杠）。按需改成自己的部署地址。
const BASE_URL = 'https://your-domain.example.com';

/** 上传图片并判断题材（/api/analyze） */
function analyze(filePath) {
  return new Promise((resolve, reject) => {
    wx.uploadFile({
      url: BASE_URL + '/api/analyze',
      filePath: filePath,
      name: 'file',
      timeout: 60000,
      success(res) {
        parseResult(res, resolve, reject);
      },
      fail(err) {
        reject(new Error('网络请求失败：' + (err.errMsg || '未知错误')));
      },
    });
  });
}

/**
 * 生成拼豆图纸（/api/generate）
 * params 字段与后端 Form 参数一一对应。
 */
function generate(filePath, params) {
  return new Promise((resolve, reject) => {
    wx.uploadFile({
      url: BASE_URL + '/api/generate',
      filePath: filePath,
      name: 'file',
      formData: normalizeParams(params),
      timeout: 300000, // I 档混元图生图约 18~25s，留足余量
      success(res) {
        parseResult(res, resolve, reject);
      },
      fail(err) {
        reject(new Error('网络请求失败：' + (err.errMsg || '未知错误')));
      },
    });
  });
}

/** 查询可用色卡品牌（/api/brands） */
function brands() {
  return get('/api/brands');
}

/** 查询重绘能力状态（/api/redraw_status） */
function redrawStatus() {
  return get('/api/redraw_status');
}

/**
 * 三档并列对比（/api/compare）：同一张图只改色数上限，出省色/均衡/保真三档。
 * 返回 { plans:[...], recommend, reason, collapsed, ... }，
 * plans 每项与 generate 同构，额外带 key/label/desc/recommended/color_saving。
 */
function compare(filePath, params) {
  return new Promise((resolve, reject) => {
    wx.uploadFile({
      url: BASE_URL + '/api/compare',
      filePath: filePath,
      name: 'file',
      formData: normalizeParams(params),
      timeout: 420000, // 最坏三档串行，留足余量
      success(res) { parseResult(res, resolve, reject); },
      fail(err) { reject(new Error('网络请求失败：' + (err.errMsg || '未知错误'))); },
    });
  });
}

/**
 * 成品熨烫模拟（/api/iron）：按温度/时间/压力/单双面算出烫后效果。
 * payload: { id, temp, seconds, pressure, double_side, cloth }
 * 返回 { before, after, metrics, size, elapsed }。
 */
function iron(payload) {
  return post('/api/iron', payload, 120000);
}

/** 采购清单（/api/bom）：色号/颗数/建议购买/包数 + 尺寸板数 */
function bom(id, options) {
  const o = options || {};
  const q = ['id=' + encodeURIComponent(id),
    'sort=' + (o.sort || 'count'),
    'waste=' + (o.waste != null ? o.waste : 0.10),
    'pack=' + (o.pack || 0),
    'bead_mm=' + (o.bead_mm || 0)].join('&');
  return get('/api/bom?' + q);
}

/** 导出文件地址（PDF / CSV / SVG / JSON），交给 downloadFile 使用 */
function exportUrl(id, format, options) {
  const o = options || {};
  const q = ['id=' + encodeURIComponent(id),
    'format=' + (format || 'pdf'),
    'codes=' + (o.codes != null ? o.codes : 1),
    'board=' + (o.board || 0)].join('&');
  return BASE_URL + '/api/export?' + q;
}

/** 普通 POST JSON 请求 */
function post(path, data, timeout) {
  return new Promise((resolve, reject) => {
    wx.request({
      url: BASE_URL + path,
      method: 'POST',
      data: data,
      header: { 'content-type': 'application/json' },
      timeout: timeout || 60000,
      success(res) {
        if (res.statusCode === 200 && res.data) {
          if (res.data.error) return reject(new Error(res.data.error));
          resolve(res.data);
        } else {
          reject(new Error('服务返回异常（' + res.statusCode + '）'));
        }
      },
      fail(err) { reject(new Error('网络请求失败：' + (err.errMsg || '未知错误'))); },
    });
  });
}

/** 普通 GET 请求 */
function get(path) {
  return new Promise((resolve, reject) => {
    wx.request({
      url: BASE_URL + path,
      method: 'GET',
      timeout: 30000,
      success(res) {
        if (res.statusCode === 200 && res.data) {
          resolve(res.data);
        } else {
          reject(new Error('服务返回异常（' + res.statusCode + '）'));
        }
      },
      fail(err) {
        reject(new Error('网络请求失败：' + (err.errMsg || '未知错误')));
      },
    });
  });
}

/** 下载图片到本地临时路径（用于保存到相册） */
function downloadImage(url) {
  return new Promise((resolve, reject) => {
    const full = url.indexOf('http') === 0 ? url : BASE_URL + url;
    wx.downloadFile({
      url: full,
      timeout: 60000,
      success(res) {
        if (res.statusCode === 200) {
          resolve(res.tempFilePath);
        } else {
          reject(new Error('图片下载失败（' + res.statusCode + '）'));
        }
      },
      fail(err) {
        reject(new Error('图片下载失败：' + (err.errMsg || '未知错误')));
      },
    });
  });
}

/** 解析 wx.uploadFile 的返回（res.data 可能是 JSON 字符串或对象） */
function parseResult(res, resolve, reject) {
  let data = res.data;
  if (typeof data === 'string') {
    try {
      data = JSON.parse(data);
    } catch (e) {
      return reject(new Error('服务返回格式异常'));
    }
  }
  if (res.statusCode !== 200) {
    return reject(new Error(data && data.error ? data.error : '服务异常（' + res.statusCode + '）'));
  }
  if (data && data.error) {
    return reject(new Error(data.error));
  }
  resolve(data);
}

/** 规整参数：布尔值转字符串，数字转字符串，防止 formData 类型问题 */
function normalizeParams(p) {
  return {
    brand: p.brand || 'mard',
    width: String(p.width || 64),
    colors: String(p.colors || 28),
    lam: String(p.lam != null ? p.lam : 0.9),
    variant: p.variant || 'C',
    blend: p.blend ? 'true' : 'false',
    dither: p.dither ? 'true' : 'false',
    flatten: String(p.flatten != null ? p.flatten : 0.25),
    cartoon: String(p.cartoon != null ? p.cartoon : 0),
    min_region: String(p.min_region != null ? p.min_region : 4),
    outline: String(p.outline || 0),
    matting: p.matting ? 'true' : 'false',
  };
}

module.exports = {
  BASE_URL,
  analyze,
  generate,
  brands,
  redrawStatus,
  compare,
  iron,
  bom,
  exportUrl,
  downloadImage,
};
