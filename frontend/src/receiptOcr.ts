import { createWorker, OEM, PSM } from 'tesseract.js'
import workerPath from 'tesseract.js/dist/worker.min.js?url'
import corePath from 'tesseract.js-core/tesseract-core-lstm.wasm.js?url'
import chinese from '@tesseract.js-data/chi_sim/4.0.0_best_int/chi_sim.traineddata.gz?url'

// 识别资源随站点发布，截图只在浏览器内处理。
export async function readReceipt(image: Blob, signal: AbortSignal) {
  signal.throwIfAborted()
  const worker = await createWorker('chi_sim', OEM.LSTM_ONLY, {
    workerPath, corePath, workerBlobURL: false, langPath: chinese.slice(0, chinese.lastIndexOf('/')),
  })
  const stop = () => void worker.terminate()
  signal.addEventListener('abort', stop)
  try {
    signal.throwIfAborted()
    await worker.setParameters({ tessedit_pageseg_mode: PSM.SPARSE_TEXT })
    return (await worker.recognize(image)).data.text
  } finally {
    signal.removeEventListener('abort', stop)
    stop()
  }
}
