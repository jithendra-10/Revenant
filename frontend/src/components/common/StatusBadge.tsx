import React from 'react';
import { getStatusBadge, getPipelineColor } from '../../lib/formatters';

interface StatusBadgeProps {
  status: string;
  className?: string;
  size?: 'sm' | 'md';
}

export const StatusBadge: React.FC<StatusBadgeProps> = ({ status, className = '', size = 'md' }) => {
  const badge = getStatusBadge(status);
  const sizeClasses = size === 'sm' ? 'px-2 py-0.5 text-xs' : 'px-2.5 py-1 text-xs';

  return (
    <span
      id={`badge-status-${status.toLowerCase()}`}
      className={`inline-flex items-center gap-1.5 font-medium rounded-md border tracking-wide whitespace-nowrap ${badge.bg} ${sizeClasses} ${className}`}
    >
      <span className={`w-1.5 h-1.5 rounded-full ${badge.dot}`} />
      <span>{badge.label}</span>
    </span>
  );
};

interface PipelineBadgeProps {
  pipeline: string;
  className?: string;
  size?: 'sm' | 'md';
}

export const PipelineBadge: React.FC<PipelineBadgeProps> = ({ pipeline, className = '', size = 'md' }) => {
  const meta = getPipelineColor(pipeline);
  const sizeClasses = size === 'sm' ? 'px-2 py-0.5 text-xs' : 'px-2.5 py-1 text-xs';

  return (
    <span
      id={`badge-pipeline-${pipeline.toLowerCase()}`}
      className={`inline-flex items-center gap-1.5 font-medium rounded-md border tracking-wide whitespace-nowrap ${meta.badge} ${sizeClasses} ${className}`}
    >
      <span className={`w-1.5 h-1.5 rounded-full ${meta.dot}`} />
      <span>{meta.label}</span>
    </span>
  );
};
