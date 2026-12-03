// 用 Jimp 读取 PNG 做像素分析;无 Jimp 则退回纯 Node(无原生 PNG 解码)。
// 检查环境:是否装了 sharp/jimp
let decoder = null;
try { decoder = await import("sharp"); console.log("using sharp"); }
catch { try { decoder = await import("jimp"); console.log("using jimp"); } catch {} }
if (!decoder) { console.log("NO_IMG_LIB"); process.exit(0); }
console.log("lib ok:", !!decoder);
