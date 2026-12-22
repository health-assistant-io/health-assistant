import React from 'react';
import { CardStyles } from '../../utils/cardStyles';

export interface ListRowProps extends Omit<React.LiHTMLAttributes<HTMLLIElement>, 'onClick'> {
  children: React.ReactNode;
  isSelected?: boolean;
  onClick?: () => void;
  className?: string;
  bare?: boolean;
}

/**
 * Full-width list item inside `ListSurface`: card tokens on the surface only,
 * divider between rows, full-row focus/hover and keyboard activation.
 */
export const ListRow: React.FC<ListRowProps> = ({
  children,
  isSelected = false,
  onClick,
  className = '',
  bare = false,
  ...rest
}) => {
  const handleKeyDown = (event: React.KeyboardEvent<HTMLLIElement>) => {
    rest.onKeyDown?.(event as never);
    if (!onClick || event.defaultPrevented || event.target !== event.currentTarget) return;
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      onClick();
    }
  };
  return (
    <li
      {...rest}
      data-list-row="true"
      className={`${bare ? `relative w-full min-w-0 ${isSelected ? 'bg-blue-50/60 dark:bg-blue-900/15' : ''}` : CardStyles.listRow(isSelected)} ${onClick ? 'cursor-pointer' : ''} ${className}`}
      onClick={onClick}
      onKeyDown={handleKeyDown}
      tabIndex={onClick ? 0 : rest.tabIndex}
      aria-current={isSelected ? 'true' : undefined}
    >
      {children}
    </li>
  );
};

export default ListRow;
