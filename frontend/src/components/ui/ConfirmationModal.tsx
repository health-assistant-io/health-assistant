import React, { useState } from 'react';
import { toast } from 'react-toastify';
import { useUIStore } from '../../store/slices/uiSlice';
import { apiDetail } from '../../api/axios';
import {
  ConfirmationModal as LibraryConfirmationModal,
} from '@neuronection/assistant-ui';

/**
 * App-side glue: the confirmation state lives in the ui store; presentation
 * comes from the library `ConfirmationModal` (ADR-006 — the store
 * subscription can't live in the library).
 */
export const ConfirmationModal: React.FC = () => {
  const { confirmationModal, hideConfirmation } = useUIStore();
  const [busy, setBusy] = useState(false);
  const open = !!confirmationModal;

  const handleConfirm = async () => {
    if (!confirmationModal || busy) return;
    setBusy(true);
    try {
      await confirmationModal.onConfirm();
    } catch (error) {
      toast.error(apiDetail(error));
    } finally {
      setBusy(false);
      hideConfirmation();
    }
  };

  return (
    <LibraryConfirmationModal
      open={open}
      onOpenChange={(next) => {
        if (!next && !busy) hideConfirmation();
      }}
      title={confirmationModal?.title ?? ''}
      description={confirmationModal?.message}
      confirmLabel={confirmationModal?.confirmLabel}
      cancelLabel={confirmationModal?.cancelLabel}
      destructive={confirmationModal?.confirmVariant === 'danger'}
      busy={busy}
      onConfirm={handleConfirm}
    />
  );
};
