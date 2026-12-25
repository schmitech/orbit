import { ChevronDown } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { EffortSelection } from '../hooks/useEffortSelection';

interface EffortPickerButtonProps {
  selection?: EffortSelection;
  wrapperClassName?: string;
}

/** Thinking-effort selector shown next to the model picker, for models that allow it. */
export function EffortPickerButton({ selection, wrapperClassName = '' }: EffortPickerButtonProps) {
  const { t } = useTranslation();
  if (!selection || selection.levels.length === 0) return null;

  return (
    <div className={`relative ${wrapperClassName}`}>
      <select
        value={selection.effort ?? ''}
        onChange={event => selection.setEffort(event.target.value || undefined)}
        aria-label={t('effortPicker.label')}
        title={t('effortPicker.label')}
        className="h-8 max-w-[130px] cursor-pointer appearance-none truncate rounded-full border border-gray-300 bg-white bg-none py-0 pl-2.5 pr-7 text-xs font-medium text-gray-800 shadow-sm transition-all motion-reduce:transition-none hover:border-gray-400 hover:shadow focus:outline-none focus-visible:ring-2 focus-visible:ring-gray-300 dark:border-white/20 dark:bg-[#1f1f1f] dark:text-gray-200 dark:hover:border-white/35 dark:focus-visible:ring-white/20"
      >
        <option value="">{t('effortPicker.default')}</option>
        {selection.levels.map(level => (
          <option key={level} value={level}>
            {t(`effortPicker.levels.${level}`, { defaultValue: level })}
          </option>
        ))}
      </select>
      <ChevronDown
        className="pointer-events-none absolute right-2 top-2 h-4 w-4 text-gray-500 dark:text-gray-300"
        aria-hidden="true"
      />
    </div>
  );
}
