import React from 'react';
import { CardStyles } from '../../utils/cardStyles';

export interface ListSurfaceProps extends React.HTMLAttributes<HTMLUListElement> {
  children: React.ReactNode;
  as?: 'ul' | 'ol';
}

/**
 * One full-width surface for every list page: card-system container tokens at
 * the surface level, rows separated by dividers, no per-row card chrome.
 */
export const ListSurface: React.FC<ListSurfaceProps> = ({ children, className = '', as = 'ul', ...rest }) => {
  const Tag = as;
  return (
    <Tag
      data-list-surface="rows"
      className={`${CardStyles.listSurface} ${className}`}
      {...rest}
    >
      {children}
    </Tag>
  );
};

export default ListSurface;
