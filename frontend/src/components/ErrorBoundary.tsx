import React from 'react';
import i18n from '../i18n';

interface Props {
  children: React.ReactNode;
  fallback?: React.ReactNode;
}

interface State {
  hasError: boolean;
}

/**
 * App-shell error boundary (0021 W3): render failures fall back to a
 * recoverable panel instead of a blank screen; logging stays sanitized.
 */
export class ErrorBoundary extends React.Component<Props, State> {
  state: State = { hasError: false };

  static getDerivedStateFromError(): State {
    return { hasError: true };
  }

  componentDidCatch(error: Error) {
    // Keep the shell alive; never log user/patient payloads.
    console.error('Application render error:', error?.name || 'Error');
  }

  private handleRetry = () => {
    this.setState({ hasError: false });
    if (typeof window !== 'undefined') window.location.reload();
  };

  private handleBack = () => {
    this.setState({ hasError: false });
    if (typeof window !== 'undefined') window.history.back();
  };

  render() {
    if (!this.state.hasError) return this.props.children;
    if (this.props.fallback) return this.props.fallback;
    return (
      <div role="alert" className="flex min-h-[60vh] w-full flex-col items-center justify-center gap-4 p-6 text-center">
        <h1 className="text-lg font-bold text-gray-900 dark:text-dark-text">{i18n.t('common.error', 'Error')}</h1>
        <div className="flex items-center gap-2">
          <button type="button" onClick={this.handleRetry} className="rounded-xl bg-blue-600 px-4 py-2 text-sm font-bold text-white hover:bg-blue-700">
            {i18n.t('common.retry', 'Retry')}
          </button>
          <button type="button" onClick={this.handleBack} className="rounded-xl border border-gray-200 bg-white px-4 py-2 text-sm font-bold text-gray-700 hover:bg-gray-50 dark:border-dark-border dark:bg-dark-surface dark:text-dark-text">
            {i18n.t('common.back', 'Back')}
          </button>
        </div>
      </div>
    );
  }
}

export default ErrorBoundary;
