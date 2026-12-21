export function endpoint(value) {
  const u = new URL(value)
  if (u.protocol !== 'https:' || u.username || u.password || u.pathname !== '/' || u.search || u.hash)
    throw Error('请使用仅包含域名和端口的 HTTPS 地址')
  return u.origin
}

export async function scan(file) {
  if (!file || file.size > 15000000) throw Error('请选择小于 15 MB 的二维码图片')
  const { default: jsQR } = await import('jsqr')
  const img = await createImageBitmap(file)
  const canvas = document.createElement('canvas')
  const scale = Math.min(1, 1600 / Math.max(img.width, img.height))
  canvas.width = img.width * scale
  canvas.height = img.height * scale
  const ctx = canvas.getContext('2d')
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height)
  img.close()
  const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height)
  const code = jsQR(pixels.data, pixels.width, pixels.height)
  if (!code?.data.startsWith('mirofish:')) throw Error('未识别到工作区二维码')
  return endpoint(code.data.slice(9))
}
