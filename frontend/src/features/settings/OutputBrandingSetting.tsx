import { useEffect, useRef, useState } from 'react'
import { settingsApi } from '../../services/api'
import { t } from '../../i18n'
import { beginExperience } from '../../analytics/experience'
import AppSwitchRow from './AppSwitchRow'
import { Btn, Row } from '../../ui'

type CustomOutroInfo = {
  available: boolean
  name: string
  duration_seconds: number
  applied_duration_seconds: number
  is_default?: boolean
  custom_available?: boolean
}
type LogoInfo = { available: boolean; name: string; is_default?: boolean; custom_available?: boolean }
type Branding = {
  enabled: boolean
  logo_enabled: boolean
  logo_position: string
  logo_size: number
  logo_opacity: number
}
const DEFAULT_BRANDING: Branding = {
  enabled: true, logo_enabled: true, logo_position: 'bottom-right', logo_size: 12, logo_opacity: 0.85,
}
const POSITIONS = [
  ['top-left', 'Üst sol'], ['top-center', 'Üst orta'], ['top-right', 'Üst sağ'],
  ['middle-left', 'Orta sol'], ['center', 'Merkez'], ['middle-right', 'Orta sağ'],
  ['bottom-left', 'Alt sol'], ['bottom-center', 'Alt orta'], ['bottom-right', 'Alt sağ'],
]

export function readOutputBranding(): Promise<boolean> {
  return settingsApi.getOutputBranding().then(settings => settings.enabled)
}

export function writeOutputBranding(value: boolean): Promise<boolean> {
  const finish = beginExperience('output_branding_save', { section: 'app', brand_outro_enabled: value })
  return settingsApi.setOutputBranding(value).then(
    settings => {
      finish('completed', { brand_outro_enabled: settings.enabled })
      return settings.enabled
    },
    error => {
      finish('failed', {}, error)
      throw error
    },
  )
}

export function OutputBrandingSwitch({ label, hint }: { label: string; hint: string }) {
  return <AppSwitchRow label={label} hint={hint} read={readOutputBranding} write={writeOutputBranding} />
}

export default function OutputBrandingSetting() {
  const [info, setInfo] = useState<CustomOutroInfo | null>(null)
  const [logo, setLogo] = useState<LogoInfo | null>(null)
  const [branding, setBranding] = useState<Branding>(DEFAULT_BRANDING)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const fileRef = useRef<HTMLInputElement>(null)
  const logoRef = useRef<HTMLInputElement>(null)

  const refresh = async () => {
    try {
      const [outroInfo, logoInfo, settings] = await Promise.all([
        settingsApi.getCustomOutputBranding(),
        settingsApi.getCustomOutputBrandingLogo(),
        settingsApi.getOutputBranding(),
      ])
      setInfo(outroInfo)
      setLogo(logoInfo)
      setBranding({ ...DEFAULT_BRANDING, ...settings })
      setError('')
    } catch {
      setError(t('Marka ayarları alınamadı.'))
    }
  }

  useEffect(() => { void refresh() }, [])

  const upload = async (file?: File) => {
    if (!file) return
    setBusy(true)
    setError('')
    try {
      setInfo(await settingsApi.uploadCustomOutputBranding(file))
    } catch (reason: any) {
      setError(reason?.response?.data?.detail || t('Outro yüklenemedi.'))
    } finally {
      setBusy(false)
      if (fileRef.current) fileRef.current.value = ''
    }
  }

  const remove = async () => {
    setBusy(true)
    setError('')
    try {
      setInfo(await settingsApi.deleteCustomOutputBranding())
    } catch {
      setError(t('Outro kaldırılamadı.'))
    } finally {
      setBusy(false)
    }
  }

  const uploadLogo = async (file?: File) => {
    if (!file) return
    setBusy(true)
    setError('')
    try {
      setLogo(await settingsApi.uploadCustomOutputBrandingLogo(file))
      await saveBranding({ logo_enabled: true })
    } catch (reason: any) {
      setError(reason?.response?.data?.detail || t('Kanal logosu yüklenemedi.'))
    } finally {
      setBusy(false)
      if (logoRef.current) logoRef.current.value = ''
    }
  }

  const removeLogo = async () => {
    setBusy(true)
    try {
      setLogo(await settingsApi.deleteCustomOutputBrandingLogo())
    } catch {
      setError(t('Kanal logosu kaldırılamadı.'))
    } finally {
      setBusy(false)
    }
  }

  const saveBranding = async (patch: Partial<Branding>) => {
    const next = { ...branding, ...patch }
    setBranding(next)
    try {
      const saved = await settingsApi.updateOutputBranding(patch)
      setBranding({ ...next, ...saved })
    } catch {
      setError(t('Logo ayarları kaydedilemedi.'))
    }
  }

  return <>
    <OutputBrandingSwitch
      label={t('Otomatik outro ekle')}
      hint={t('Her yeni videonun sonuna seçtiğiniz outro videosunu ekler. Özel video yoksa EKRAN KESİTİ kanalının hazır 3 saniyelik Outro videosu eklenir.')}
    />
    <Row label={t('Kendi outro videon')} hint={t('MP4, MOV, M4V, MKV veya WebM · En fazla 100 MB · Videonun sonuna ilk 3 saniyesi eklenir.')}>
      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 8 }}>
        <input ref={fileRef} type="file" accept="video/mp4,video/quicktime,video/x-m4v,video/x-matroska,video/webm,.mp4,.mov,.m4v,.mkv,.webm" disabled={busy} onChange={event => void upload(event.target.files?.[0])} />
        {info?.available && <span>{info.is_default ? t('Hazır EKRAN KESİTİ Outro') : t('Yüklü özel Outro')} · {info.duration_seconds.toFixed(1)} sn · {t('Son 3 saniye kullanılır')}</span>}
        {info?.custom_available && <Btn size="sm" variant="danger" disabled={busy} onClick={() => void remove()}>{t('Özel outroyu kaldır (varsayılana dön)')}</Btn>}
      </div>
    </Row>
    <Row label={t('Kanal logosu')} hint={t('PNG, JPG veya WebP · En fazla 10 MB · Videonun üzerine filigran olarak uygulanır.')}>
      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 8 }}>
        <input ref={logoRef} type="file" accept="image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp" disabled={busy} onChange={event => void uploadLogo(event.target.files?.[0])} />
        {logo?.available && <span>{logo.is_default ? t('Hazır varsayılan kanal logosu') : t('Yüklü özel kanal logosu')}: {logo.name}</span>}
        {logo?.custom_available && <Btn size="sm" variant="danger" disabled={busy} onClick={() => void removeLogo()}>{t('Özel logoyu kaldır (varsayılana dön)')}</Btn>}
        <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <input type="checkbox" checked={branding.logo_enabled} disabled={!logo?.available || busy} onChange={event => void saveBranding({ logo_enabled: event.target.checked })} />
          {t('Kanal logosunu videolara ekle')}
        </label>
      </div>
    </Row>
    <Row label={t('Logo konumu')} hint={t('Videoda logonun yerleşeceği alanı seçin.')}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(76px, 1fr))', gap: 6, maxWidth: 340 }}>
        {POSITIONS.map(([value, label]) => (
          <Btn key={value} size="sm" variant={branding.logo_position === value ? 'cta' : 'default'} disabled={!logo?.available || busy} onClick={() => void saveBranding({ logo_position: value })}>{t(label)}</Btn>
        ))}
      </div>
    </Row>
    <Row label={t('Logo boyutu')} hint={t('Video genişliğinin yüzdesi.')}>
      <input type="range" min="4" max="35" value={branding.logo_size} disabled={!logo?.available || busy} onChange={event => setBranding(current => ({ ...current, logo_size: Number(event.target.value) }))} onMouseUp={event => void saveBranding({ logo_size: Number(event.currentTarget.value) })} onTouchEnd={event => void saveBranding({ logo_size: Number((event.currentTarget as HTMLInputElement).value) })} />
      <span>{branding.logo_size}%</span>
    </Row>
    <Row label={t('Logo saydamlığı')} hint={t('Yüzde 10 ile 100 arasında.')}>
      <input type="range" min="10" max="100" value={Math.round(branding.logo_opacity * 100)} disabled={!logo?.available || busy} onChange={event => setBranding(current => ({ ...current, logo_opacity: Number(event.target.value) / 100 }))} onMouseUp={event => void saveBranding({ logo_opacity: Number(event.currentTarget.value) / 100 })} onTouchEnd={event => void saveBranding({ logo_opacity: Number((event.currentTarget as HTMLInputElement).value) / 100 })} />
      <span>{Math.round(branding.logo_opacity * 100)}%</span>
    </Row>
    {error && <div role="alert" style={{ color: 'var(--color-danger, #c33)' }}>{error}</div>}
  </>
}
