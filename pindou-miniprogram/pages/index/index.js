const api = require('../../utils/api');
const { BRANDS, PHOTO_MODES, VARIANTS } = require('../../utils/config');

const THEME_KEY = 'pindou-theme';

Page({
  data: {
    // 主题：light / dark
    theme: 'light',

    // 视图状态：pick（选图）/ config（参数）/ result（结果）
    viewState: 'pick',

    // 品牌/模式选项
    brands: BRANDS,
    brandLabels: BRANDS.map(b => b.label),
    brandIndex: 0,
    photoModes: PHOTO_MODES,
    photoModeIndex: 0,
    variants: VARIANTS,
    variantIndex: 1, // 默认 C

    // 图片
    imagePath: '',       // 本地临时路径（上传用）
    imagePreview: '',    // 展示用

    // 参数（对齐后端 Form）
    width: 64,
    colors: 28,
    lam: 0.9,
    flatten: 0.25,
    cartoon: 0.55,
    minRegion: 4,
    blend: true,
    dither: false,
    matting: true,
    outline: 0,

    // 图像类型：photo / graphic
    kind: 'photo',

    // 生成状态
    generating: false,
    statusText: '',

    // 结果
    result: null,
    statsRows: [],       // 格式化后的指标 [{label, value, good}]
    legend: [],

    // 错误提示
    errorMsg: '',
    // 重绘是否可用
    redrawAvailable: false,

    // 三档对比（/api/compare）
    comparing: false,
    plans: [],          //  [{key,label,desc,recommended,color_saving,preview,stats,colors,grid}]
    compareReason: '',
    compareOn: false,

    // 熨烫预览（/api/iron）
    ironOn: false,
    ironing: false,
    temp: 160,
    seconds: 15,
    pressure: 0.5,
    doubleSide: false,
    cloth: true,
    ironBefore: '',
    ironAfter: '',
    ironMetrics: null,
    ironAdvice: [],

    // 采购清单（/api/bom）
    bomOn: false,
    bomLoading: false,
    bomRows: [],
    bomSummary: null,
  },

  onLoad() {
    let theme = 'light';
    try {
      const saved = wx.getStorageSync(THEME_KEY);
      if (saved === 'dark' || saved === 'light') theme = saved;
    } catch (e) {}
    this.setData({ theme: theme });
    // 检查云端重绘能力（失败不影响主流程）
    api.redrawStatus().then(s => {
      this.setData({ redrawAvailable: !!(s && s.available) });
    }).catch(() => {});
  },

  // ---------- 主题 ----------
  toggleTheme() {
    const next = this.data.theme === 'dark' ? 'light' : 'dark';
    this.setData({ theme: next });
    try { wx.setStorageSync(THEME_KEY, next); } catch (e) {}
  },

  // ---------- 选图 ----------
  chooseImage() {
    const self = this;
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      sourceType: ['album', 'camera'],
      sizeType: ['compressed'],
      success(res) {
        const file = res.tempFiles[0];
        self.setData({
          imagePath: file.tempFilePath,
          imagePreview: file.tempFilePath,
          viewState: 'config',
          errorMsg: '',
          result: null,
        });
        // 上传后让后端判断题材，自动选参数
        self.setData({ statusText: '正在识别图片题材…' });
        api.analyze(file.tempFilePath).then(a => {
          const kind = a.kind === 'graphic' ? 'graphic' : 'photo';
          const patch = { kind: kind, statusText: '' };
          const s = a.suggest || {};
          if (s.width) patch.width = s.width;
          if (s.colors) patch.colors = s.colors;
          if (s.lam !== undefined) patch.lam = s.lam;
          if (s.flatten !== undefined) patch.flatten = s.flatten;
          if (s.cartoon !== undefined) patch.cartoon = s.cartoon;
          if (s.min_region !== undefined) patch.minRegion = s.min_region;
          // 照片默认 R 区域模式
          if (kind === 'photo') patch.photoModeIndex = 0;
          self.setData(patch);
          wx.showToast({ title: kind === 'photo' ? '识别为照片' : '识别为图形', icon: 'none' });
        }).catch(() => {
          self.setData({ statusText: '' }); // 识别失败不影响手选参数
        });
      },
      fail(err) {
        // 用户取消不算错误
        if (err.errMsg && err.errMsg.indexOf('cancel') === -1) {
          wx.showToast({ title: '选择图片失败', icon: 'none' });
        }
      },
    });
  },

  changeImage() {
    this.setData({ viewState: 'pick' });
  },

  // ---------- 参数绑定 ----------
  onBrandChange(e) {
    this.setData({ brandIndex: Number(e.detail.value) });
  },
  onKindChange(e) {
    const kind = e.currentTarget.dataset.kind;
    const patch = { kind: kind };
    if (kind === 'graphic') {
      patch.colors = 12;
      patch.lam = 0.5;
      patch.flatten = 0.25;
    } else {
      patch.colors = 24;
      patch.lam = 0.3;
      patch.cartoon = 0.55;
    }
    this.setData(patch);
  },
  onPhotoModeChange(e) {
    this.setData({ photoModeIndex: Number(e.currentTarget.dataset.index) });
  },
  onVariantChange(e) {
    this.setData({ variantIndex: Number(e.currentTarget.dataset.index) });
  },
  onWidthChange(e) { this.setData({ width: Number(e.detail.value) }); },
  onColorsChange(e) { this.setData({ colors: Number(e.detail.value) }); },
  onLamChange(e) { this.setData({ lam: Number(e.detail.value) }); },
  onFlattenChange(e) { this.setData({ flatten: Number(e.detail.value) }); },
  onCartoonChange(e) { this.setData({ cartoon: Number(e.detail.value) }); },
  onMinRegionChange(e) { this.setData({ minRegion: Number(e.detail.value) }); },
  onBlendChange(e) { this.setData({ blend: e.detail.value }); },
  onDitherChange(e) { this.setData({ dither: e.detail.value }); },
  onMattingChange(e) { this.setData({ matting: e.detail.value }); },
  onOutlineChange(e) { this.setData({ outline: Number(e.detail.value) }); },

  // 数字输入（精确值）
  onNumberInput(e) {
    const field = e.currentTarget.dataset.field;
    let v = Number(e.detail.value);
    if (!isFinite(v)) return;
    this.setData({ [field]: v });
  },

  // ---------- 生成 ----------
  startGenerate() {
    if (!this.data.imagePath) {
      wx.showToast({ title: '请先选择图片', icon: 'none' });
      return;
    }
    const params = this.buildParams();
    const variant = params.variant;

    this.setData({
      generating: true,
      viewState: 'result',
      statusText: variant === 'I' ? '混元正在重绘画作（约 20 秒）…' : '正在生成拼豆图纸…',
      errorMsg: '',
      result: null,
    });

    api.generate(d.imagePath, params).then(data => {
      this.setData({
        generating: false,
        result: data,
        statusText: '',
        statsRows: buildStats(data.stats),
        legend: (data.legend || []).slice(0, 60),
      });
    }).catch(err => {
      this.setData({
        generating: false,
        errorMsg: err.message || '生成失败',
        statusText: '',
      });
    });
  },

  retryGenerate() {
    this.setData({ viewState: 'config' });
  },

  // ---------- 三档并列对比 ----------
  startCompare() {
    if (!this.data.imagePath) return;
    const params = this.buildParams();
    this.setData({ comparing: true, compareOn: false, errorMsg: '' });
    wx.showLoading({ title: '正在生成三档方案…' });
    api.compare(this.data.imagePath, params).then(data => {
      wx.hideLoading();
      const plans = (data.plans || []).map(p => ({
        key: p.key || '',
        label: p.label || '',
        desc: p.desc || '',
        recommended: !!p.recommended,
        colorSaving: p.color_saving != null ? p.color_saving : '',
        preview: p.preview || '',
        grid: p.grid || '',
        colors: p.stats ? p.stats.colors : (p.colors || 0),
        cellMae: p.stats ? p.stats.cell_mae : null,
      }));
      this.setData({
        comparing: false,
        compareOn: true,
        plans: plans,
        compareReason: data.reason || '',
      });
    }).catch(err => {
      wx.hideLoading();
      this.setData({ comparing: false });
      wx.showToast({ title: '对比失败：' + (err.message || '未知错误'), icon: 'none' });
    });
  },

  closeCompare() { this.setData({ compareOn: false }); },

  // 采用某个对比方案：把它的用色数写回参数并重新生成
  adoptPlan(e) {
    const idx = Number(e.currentTarget.dataset.index);
    const p = this.data.plans[idx];
    if (!p) return;
    const patch = { compareOn: false, colors: p.colors };
    // 用色数需要落在滑块区间内
    if (p.colors < 6) patch.colors = 6;
    if (p.colors > 60) patch.colors = 60;
    this.setData(patch, () => this.startGenerate());
  },

  // ---------- 熨烫预览 ----------
  openIron() {
    if (!this.data.result || !this.data.result.id) {
      wx.showToast({ title: '请先生成图纸', icon: 'none' });
      return;
    }
    this.setData({ ironOn: true });
    this.runIron();
  },
  closeIron() { this.setData({ ironOn: false }); },

  onTempChange(e) { this.setData({ temp: Number(e.detail.value) }); },
  onSecondsChange(e) { this.setData({ seconds: Number(e.detail.value) }); },
  onPressureChange(e) { this.setData({ pressure: Number(e.detail.value) }); },
  onDoubleSideChange(e) { this.setData({ doubleSide: e.detail.value }); },
  onClothChange(e) { this.setData({ cloth: e.detail.value }); },

  runIron() {
    if (this.data.ironing) return;
    const d = this.data;
    this.setData({ ironing: true });
    api.iron({
      id: d.result.id,
      temp: d.temp, seconds: d.seconds, pressure: d.pressure,
      double_side: d.doubleSide, cloth: d.cloth,
    }).then(data => {
      const m = data.metrics || {};
      this.setData({
        ironing: false,
        ironBefore: data.before || '',
        ironAfter: data.after || '',
        ironMetrics: m,
        ironAdvice: m.advice || [],
      });
    }).catch(err => {
      this.setData({ ironing: false });
      wx.showToast({ title: '熨烫模拟失败：' + (err.message || ''), icon: 'none' });
    });
  },

  // ---------- 采购清单 ----------
  openBom() {
    if (!this.data.result || !this.data.result.id) {
      wx.showToast({ title: '请先生成图纸', icon: 'none' });
      return;
    }
    this.setData({ bomOn: true });
    this.loadBom();
  },
  closeBom() { this.setData({ bomOn: false }); },

  loadBom() {
    if (!this.data.result) return;
    this.setData({ bomLoading: true });
    api.bom(this.data.result.id).then(data => {
      const rows = data.items || data.rows || [];
      this.setData({
        bomLoading: false,
        bomRows: Array.isArray(rows) ? rows.map(r => ({
          code: r.code || '', name: r.name || '',
          count: r.count != null ? r.count : (r.beads || 0),
          buy: r.buy != null ? r.buy : (r.suggest != null ? r.suggest : ''),
        })) : [],
        bomSummary: data.summary || data.size || null,
      });
    }).catch(err => {
      this.setData({ bomLoading: false });
      wx.showToast({ title: '采购清单失败：' + (err.message || ''), icon: 'none' });
    });
  },

  // ---------- 导出（PDF / CSV）到相册或文档 ----------
  exportFile(e) {
    const fmt = e.currentTarget.dataset.format || 'pdf';
    if (!this.data.result || !this.data.result.id) return;
    const self = this;
    const url = api.exportUrl(this.data.result.id, fmt);
    wx.showLoading({ title: '导出中…' });
    wx.downloadFile({
      url: url,
      timeout: 60000,
      success(res) {
        wx.hideLoading();
        if (res.statusCode !== 200) {
          wx.showToast({ title: '导出失败（' + res.statusCode + '）', icon: 'none' });
          return;
        }
        if (fmt === 'pdf') {
          wx.openDocument({ filePath: res.tempFilePath, showMenu: true });
        } else {
          // CSV 等文本：保存后提示（小程序不能直接打开任意文本文件）
          wx.saveImageToPhotosAlbum({
            filePath: res.tempFilePath,
            fail() { wx.showToast({ title: '已下载，请在文件中查看', icon: 'none' }); },
          });
        }
      },
      fail() { wx.hideLoading(); wx.showToast({ title: '导出失败，请稍后重试', icon: 'none' }); },
    });
  },

  /** 组装后端 Form 参数（generate / compare 共用，避免两处参数漂移） */
  buildParams() {
    const d = this.data;
    const photoMode = d.kind === 'photo' ? PHOTO_MODES[d.photoModeIndex].key : '';
    const variant = d.kind === 'graphic'
      ? 'G'
      : (photoMode === 'X'
          ? VARIANTS[d.variantIndex].key
          : photoMode);
    return {
      brand: BRANDS[d.brandIndex].key,
      width: d.width,
      colors: d.colors,
      lam: d.lam,
      variant: variant,
      blend: d.blend && variant === 'D',
      dither: d.dither,
      flatten: d.flatten,
      cartoon: photoMode === 'G' ? d.cartoon : 0,
      min_region: d.minRegion,
      outline: d.kind === 'graphic' ? 0 : d.outline,
      matting: d.matting && photoMode === 'R',
    };
  },

  // ---------- 保存图纸到相册 ----------
  saveDraft() {
    if (!this.data.result) return;
    const self = this;
    wx.showLoading({ title: '保存中…' });
    api.downloadImage(this.data.result.draft).then(tempPath => {
      return new Promise((resolve, reject) => {
        wx.saveImageToPhotosAlbum({
          filePath: tempPath,
          success: resolve,
          fail(err) {
            // 权限被拒时引导用户开启
            if (err.errMsg && err.errMsg.indexOf('auth deny') !== -1) {
              wx.openSetting({});
            }
            reject(err);
          },
        });
      });
    }).then(() => {
      wx.hideLoading();
      wx.showToast({ title: '图纸已保存到相册', icon: 'success' });
    }).catch(err => {
      wx.hideLoading();
      if (!err || (err.errMsg && err.errMsg.indexOf('cancel') === -1)) {
        wx.showToast({ title: '保存失败，请检查相册权限', icon: 'none' });
      }
    });
  },

  // 预览大图
  previewImage(e) {
    const url = e.currentTarget.dataset.url;
    if (!url) return;
    const full = url.indexOf('http') === 0 ? url : api.BASE_URL + url;
    wx.previewImage({ urls: [full], current: full });
  },
});

/** 把后端 stats 转成小程序列表行（WXML 不支持复杂表达式，这里预处理） */
function buildStats(s) {
  if (!s) return [];
  const rows = [
    { label: '逐格色差', value: fmt(s.cell_mae), good: s.cell_mae < 5 },
    { label: '感知色差', value: fmt(s.perceived_mae), good: s.perceived_mae < 4 },
    { label: '用色数', value: String(s.colors), good: true },
    { label: '孤立豆', value: s.isolated + '%', good: s.isolated < 4 },
    { label: '异色边界', value: fmt(s.edges), good: true },
    { label: '耗时', value: s.total_ms + 'ms', good: true },
  ];
  if (s.edited) rows.splice(5, 0, { label: '手改格数', value: String(s.edited), good: true });
  return rows;
}

function fmt(v) {
  if (v == null) return '-';
  return typeof v === 'number' ? (Number.isInteger(v) ? String(v) : v.toFixed(2)) : String(v);
}
