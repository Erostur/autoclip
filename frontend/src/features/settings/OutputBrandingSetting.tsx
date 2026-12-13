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
}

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
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const fileRef = useRef<HTMLInputElement>(null)

  const refresh = async () => {
    try {
      setInfo(await settingsApi.getCustomOutputBranding())
      setError('')
    } catch {
      setError(t('Outro bilgisi alınamadı.'))
    }
  }

  useEffect(() => { void refresh() }, [])

  const upload = async (file?: File) => {
    if (!file) return
    setBusy(true)
    setError('')
    try {
      const saved = await settingsApi.uploadCustomOutputBranding(file)
      setInfo(saved)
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

  return <>
    <OutputBrandingSwitch
      label={t('Otomatik outro ekle')}
      hint={t('Her yeni videonun sonuna seçtiğiniz outro videosunu ekler. Özel video yoksa AutoClip kapanış animasyonu kullanılır.')}
    />
    <Row label={t('Kendi outro videon')} hint={t('MP4, MOV, M4V, MKV veya WebM · En fazla 100 MB · Videonun ilk 3 saniyesi kullanılır.')}>
      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 8 }}>
        <input
          ref={fileRef}
          type="file"
          accept="video/mp4,video/quicktime,video/x-m4v,video/x-matroska,video/webm,.mp4,.mov,.m4v,.mkv,.webm"
          disabled={busy}
          onChange={event => void upload(event.target.files?.[0])}
        />
        {info?.available && <span>{t('Yüklü outro')} · {info.duration_seconds.toFixed(1)} sn {info.duration_seconds > 3 ? t('(ilk 3 saniye kullanılır)') : ''}</span>}
        {info?.available && <Btn size="sm" variant="secondary" disabled={busy} onClick={() => void remove()}>{t('Özel outroyu kaldır')}</Btn>}
        {error && <span role="alert" style={{ color: 'var(--color-danger, #c33)' }}>{error}</span>}
      </div>
    </Row>
  </>
}
