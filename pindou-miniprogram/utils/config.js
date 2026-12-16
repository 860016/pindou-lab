/** 拼豆参数选项（对齐网页版） */

const BRANDS = [
  { key: 'mard', label: 'MARD 291 色（国内主流）' },
  { key: 'artkal_m', label: 'Artkal M 219 色' },
  { key: 'perler', label: 'Perler 102 色' },
  { key: 'hama', label: 'Hama Midi 91 色' },
  { key: 'artkal_r', label: 'Artkal R 5mm 88 色' },
];

// 照片处理模式：R 区域管线 / I 混元重绘 / G 卡通化 / X 直转
const PHOTO_MODES = [
  { key: 'R', label: 'R 区域', desc: '抠图换白底 + 色度分区 + 亮度分档，人像/暗物体/逆光通用' },
  { key: 'I', label: 'I 重绘', desc: '混元生成式重绘：照片画成平涂插画再量化，约 18~25 秒' },
  { key: 'G', label: 'G 卡通', desc: '写实照片压成色块，卡通化强度可调' },
  { key: 'X', label: 'X 直转', desc: '原图直转，可选算法档位 S/C/D' },
];

// 算法档位（仅 X 直转模式使用）
const VARIANTS = [
  { key: 'S', label: 'S 直映射' },
  { key: 'C', label: 'C +ICM' },
  { key: 'D', label: 'D +混色' },
];

module.exports = { BRANDS, PHOTO_MODES, VARIANTS };
