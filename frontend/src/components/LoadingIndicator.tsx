import React from 'react';
import '@/styles/loading.css';

type LoadingIndicatorProps = {
  label?: string;
  ariaLabel?: string;
  size?: 'small' | 'medium' | 'large';
  variant?: 'dots' | 'spinner';
  className?: string;
};

export const LoadingIndicator: React.FC<LoadingIndicatorProps> = ({
  label,
  ariaLabel,
  size = 'medium',
  variant = 'dots',
  className = '',
}) => (
  <span className={`mk-loading mk-loading--${size} ${className}`.trim()} role="status" aria-live="polite" aria-label={ariaLabel}>
    {variant === 'spinner' ? (
      <span className="mk-loading__spinner" aria-hidden="true" />
    ) : (
      <span className="mk-loading__dots" aria-hidden="true">
        <span />
        <span />
        <span />
      </span>
    )}
    {label && <span className="mk-loading__label">{label}</span>}
  </span>
);

export default LoadingIndicator;
