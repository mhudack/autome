import { Capacitor, registerPlugin } from '@capacitor/core'
import { IS_NATIVE } from './config'

export interface BarcodeScanResult {
  code?: string
  format?: string
  cancelled: boolean
}

interface BarcodeScannerPlugin {
  scan(): Promise<BarcodeScanResult>
  isAvailable(): Promise<{ available: boolean }>
}

// Custom native plugin — ios/App/App/BarcodeScannerPlugin.swift.
const BarcodeScanner = registerPlugin<BarcodeScannerPlugin>('BarcodeScanner')

export type NativeBarcodeOutcome =
  | { kind: 'scanned'; code: string; format?: string }
  | { kind: 'cancelled' }
  | { kind: 'denied'; message: string }
  | { kind: 'busy' }
  | { kind: 'fallback' }

/** True when running in a Capacitor iOS shell that registers BarcodeScanner.
 *  Older TestFlight shells and web browsers return false and fall back to the
 *  lazy `html5-qrcode` webview scanner. */
export function canUseNativeBarcodeScanner(): boolean {
  if (!IS_NATIVE) return false
  try {
    return Capacitor.isPluginAvailable('BarcodeScanner')
  } catch {
    return false
  }
}

function errorCodeOf(err: unknown): string {
  if (err && typeof err === 'object' && 'code' in err && typeof (err as { code?: unknown }).code === 'string') {
    return (err as { code: string }).code
  }
  return ''
}

/** Open the native full-screen AVFoundation barcode scanner on iOS.
 *  Returns `{ kind: 'fallback' }` when unavailable/unimplemented so callers can
 *  seamlessly fall back to `html5-qrcode`. */
export async function scanNativeBarcode(): Promise<NativeBarcodeOutcome> {
  if (!canUseNativeBarcodeScanner()) return { kind: 'fallback' }
  try {
    const avail = await BarcodeScanner.isAvailable()
    if (!avail?.available) return { kind: 'fallback' }
    const res = await BarcodeScanner.scan()
    if (res.cancelled || !res.code) return { kind: 'cancelled' }
    return { kind: 'scanned', code: res.code, format: res.format }
  } catch (err: unknown) {
    const code = errorCodeOf(err)
    if (code === 'PERMISSION_DENIED') {
      return {
        kind: 'denied',
        message: 'Camera permission denied. Enable Camera access in Settings to scan barcodes.',
      }
    }
    if (code === 'BUSY') return { kind: 'busy' }
    return { kind: 'fallback' }
  }
}
