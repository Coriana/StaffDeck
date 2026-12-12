import { useEffect, useRef, useState } from 'react';
import QRCode from 'qrcode';
import { notify } from '@/components/ui/app-toast';

import { Input } from '@/components/ui';
import { Button as UIButton } from '@/components/ui/button';

import { api, TENANT_ID } from '../../api/client';
import type { ChannelBindingRead } from '../../types';
import { StatusBadge } from '../scheduled-tasks/StatusBadge';

type WechatQrcodeResponse = {
  qrcode?: string;
  qrcode_img_content?: string;
  qrcode_img_url?: string;
};

type WechatQrcodeStatusResponse = {
  status?: string;
};

type QrState = {
  qrcode: string;
  content: string;
  imageUrl: string;
};

const PRIMARY_BUTTON_CLASS =
  'h-8 gap-1 rounded-[10px] bg-[#18181a] px-5 text-[12px] font-normal text-white hover:bg-[#303030]';
const OUTLINE_BUTTON_CLASS =
  'h-8 gap-1 rounded-[10px] border-[#e3e7f1] px-5 text-[12px] font-normal text-[#464c5e] hover:bg-[#f6f6f6] hover:text-[#18181a]';

export default function WechatSetup({
  binding,
  onChanged,
}: {
  binding: ChannelBindingRead;
  onChanged: () => void;
}) {
  const [qr, setQr] = useState<QrState | null>(null);
  const [qrStatus, setQrStatus] = useState('');
  const [qrLoading, setQrLoading] = useState(false);
  const [verifyCode, setVerifyCode] = useState('');
  const qrSessionRef = useRef(0);
  const pollTimerRef = useRef<number | null>(null);
  const verifyCodeRef = useRef('');

  useEffect(() => {
    return () => {
      qrSessionRef.current += 1;
      clearPollTimer();
    };
  }, []);

  useEffect(() => {
    resetQrFlow();
  }, [binding.id]);

  function clearPollTimer() {
    if (pollTimerRef.current != null) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }

  function resetQrFlow() {
    qrSessionRef.current += 1;
    clearPollTimer();
    verifyCodeRef.current = '';
    setVerifyCode('');
    setQr(null);
    setQrStatus('');
  }

  async function startQr(bindingId: string) {
    const session = ++qrSessionRef.current;
    clearPollTimer();
    verifyCodeRef.current = '';
    setVerifyCode('');
    setQrLoading(true);
    setQrStatus('');
    try {
      const result = await api.post<WechatQrcodeResponse>(
        `/api/enterprise/channels/${bindingId}/wechat/qrcode?tenant_id=${TENANT_ID}`,
      );
      const code = String(result.qrcode || '');
      const content = String(result.qrcode_img_content || result.qrcode_img_url || '');
      if (!code || !content) throw new Error('Failed to get the WeChat QR code');
      const imageUrl = await QRCode.toDataURL(content, { width: 220, margin: 1 });
      if (session !== qrSessionRef.current) return;
      setQr({ qrcode: code, content, imageUrl });
      setQrStatus('wait');
      scheduleStatusPoll(bindingId, code, session);
    } catch (error) {
      if (session === qrSessionRef.current) {
        notify.error(error instanceof Error ? error.message : 'Failed to get the WeChat QR code');
      }
    } finally {
      if (session === qrSessionRef.current) setQrLoading(false);
    }
  }

  function scheduleStatusPoll(bindingId: string, code: string, session: number) {
    clearPollTimer();
    pollTimerRef.current = window.setTimeout(() => {
      void pollQrStatus(bindingId, code, session);
    }, 2000);
  }

  async function pollQrStatus(bindingId: string, code: string, session: number) {
    try {
      const submittedCode = verifyCodeRef.current.trim();
      const verifyParam = submittedCode
        ? `&verify_code=${encodeURIComponent(submittedCode)}`
        : '';
      const result = await api.get<WechatQrcodeStatusResponse>(
        `/api/enterprise/channels/${bindingId}/wechat/qrcode-status?tenant_id=${TENANT_ID}&qrcode=${encodeURIComponent(code)}${verifyParam}`,
      );
      if (session !== qrSessionRef.current) return;
      const status = String(result.status || 'wait');
      if (status === 'confirmed') {
        resetQrFlow();
        notify.success('WeChat connected');
        onChanged();
        return;
      }
      if (status === 'binded_redirect') {
        resetQrFlow();
        notify.success('This WeChat account was already connected. Connection restored');
        onChanged();
        return;
      }
      if (status === 'expired' || status === 'verify_code_blocked') {
        setQrStatus(status);
        return;
      }
      setQrStatus(status);
      scheduleStatusPoll(bindingId, code, session);
    } catch (error) {
      if (session !== qrSessionRef.current) return;
      clearPollTimer();
      notify.error(error instanceof Error ? error.message : 'Failed to confirm connection status');
    }
  }

  function submitVerifyCode() {
    const code = verifyCode.trim();
    if (!code) return;
    verifyCodeRef.current = code;
  }

  const sessionExpired = Boolean(
    binding.session_expired ?? binding.config_json?.session_expired,
  );
  const trulyExpired = binding.status === 'expired';
  const recovering = sessionExpired && !trulyExpired;
  const showScanButton = !qr && (trulyExpired || binding.status === 'pending');
  const showRescanButton =
    !qr && !recovering && binding.status === 'active' && binding.connected;

  const qrHint =
    qrStatus === 'expired'
      ? 'QR code expired. Please get a new one'
      : qrStatus === 'verify_code_blocked'
        ? 'Too many incorrect attempts. Please scan again'
        : qrStatus === 'need_verifycode'
          ? 'Check WeChat on your phone and enter the number shown'
          : qrStatus === 'scaned' || qrStatus === 'scaned_but_redirect'
            ? 'Scanned. Please confirm on your phone'
            : 'Scan the QR code with WeChat to finish connecting';

  return (
    <>
      {recovering && (
        <span className="flex items-center gap-[6px]">
          <StatusBadge tone="orange">Recovering</StatusBadge>
          <span className="text-[12px] text-[#858b9c]">Session recovery in progress. Retrying automatically</span>
        </span>
      )}
      {trulyExpired && (
        <span className="text-[12px] text-[#d20b0b]">Session expired. Please scan the QR code again to reconnect.</span>
      )}
      {showScanButton && (
        <div className="flex items-center gap-[8px]">
          <UIButton
            onClick={() => void startQr(binding.id)}
            disabled={qrLoading}
            className={PRIMARY_BUTTON_CLASS}
          >
            {qrLoading ? 'Fetching QR code…' : trulyExpired ? 'Scan Again' : 'Scan to Connect'}
          </UIButton>
        </div>
      )}
      {showRescanButton && (
        <div className="flex items-center gap-[8px]">
          <UIButton
            variant="outline"
            onClick={() => void startQr(binding.id)}
            disabled={qrLoading}
            className={OUTLINE_BUTTON_CLASS}
          >
            {qrLoading ? 'Fetching QR code…' : 'Scan Again'}
          </UIButton>
        </div>
      )}
      {qr && (
        <div className="flex flex-col items-center gap-[10px] rounded-[10px] bg-[#fafbfc] p-[16px]">
          <img
            src={qr.imageUrl}
            alt="WeChat connection QR code"
            className="size-[180px] rounded-[8px] border border-[#eef0f4]"
          />
          <span className="text-[12px] text-[#858b9c]">{qrHint}</span>
          {qrStatus === 'need_verifycode' && (
            <div className="flex items-center gap-[8px]">
              <Input
                value={verifyCode}
                onChange={(event) =>
                  setVerifyCode(event.target.value.replace(/\D/g, '').slice(0, 8))
                }
                placeholder="Numeric code"
                inputMode="numeric"
                className="h-8 w-[140px] rounded-[10px] text-[12px]"
              />
              <UIButton
                onClick={submitVerifyCode}
                disabled={!verifyCode.trim()}
                className={PRIMARY_BUTTON_CLASS}
              >
                OK
              </UIButton>
            </div>
          )}
          {qrStatus === 'expired' || qrStatus === 'verify_code_blocked' ? (
            <UIButton
              onClick={() => void startQr(binding.id)}
              disabled={qrLoading}
              className={PRIMARY_BUTTON_CLASS}
            >
              {qrLoading
                ? 'Fetching QR code…'
                : qrStatus === 'expired'
                  ? 'Refresh QR Code'
                  : 'Scan Again'}
            </UIButton>
          ) : (
            <UIButton variant="outline" onClick={resetQrFlow} className={OUTLINE_BUTTON_CLASS}>
              Cancel
            </UIButton>
          )}
          <div className="flex max-w-full flex-col items-center gap-[4px]">
            <span className="text-[11px] text-[#a0a6b8]">If scanning fails, copy the content below and open it manually</span>
            <code className="max-w-[420px] text-center text-[11px] leading-[1.5] break-all select-all text-[#858b9c]">
              {qr.content}
            </code>
          </div>
        </div>
      )}
    </>
  );
}
