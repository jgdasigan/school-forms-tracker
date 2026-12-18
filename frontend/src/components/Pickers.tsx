import type { ReactNode } from 'react'
import { Check, ChevronDown } from 'lucide-react'
import { useFilter } from 'react-aria'
import { Button, ComboBox, FieldError, Group, Input, Label, ListBox, ListBoxItem, Popover, Select, SelectValue } from 'react-aria-components'
import './pickers.css'

export type Choice = { value: string | number; label: string }

export type PickerFieldProps = {
  label?: ReactNode
  'aria-label'?: string
  name?: string
  required?: boolean
  disabled?: boolean
  className?: string
}

export function Dropdown({
  label, 'aria-label': ariaLabel, name, className = '', options, value, defaultValue, onChange,
  required, disabled, placeholder = 'Select an option', animateSelection = false, compact = false,
}: PickerFieldProps & {
  options: readonly Choice[]
  value?: string | number
  defaultValue?: string | number
  onChange?: (value: string) => void
  placeholder?: string
  animateSelection?: boolean
  compact?: boolean
}) {
  return (
    <Select aria-label={ariaLabel} className={`picker-field picker-select${compact ? ' picker-select--compact' : ''} ${className}`} name={name}
      isRequired={required} isDisabled={disabled} placeholder={placeholder}
      value={value === undefined ? undefined : options.some(option => String(option.value) === String(value)) ? String(value) : null}
      defaultValue={defaultValue === undefined ? undefined : String(defaultValue)}
      onChange={key => onChange?.(key === null ? '' : String(key))}>
      <DropdownContent label={label} options={options} animateSelection={animateSelection} compact={compact} />
    </Select>
  )
}

export function SearchableDropdown({
  label, 'aria-label': ariaLabel, className = '', options, value, onChange,
  disabled, placeholder = 'Search options',
}: Pick<PickerFieldProps, 'label' | 'aria-label' | 'className' | 'disabled'> & {
  options: readonly Choice[]
  value?: string | number
  onChange: (value: string) => void
  placeholder?: string
}) {
  const { contains } = useFilter({ sensitivity: 'base' })
  return (
    <ComboBox aria-label={ariaLabel} className={`picker-field ${className}`} isDisabled={disabled}
      defaultItems={toPickerItems(options)} value={value == null ? null : String(value)}
      defaultFilter={(text, input) => input.trim().split(/[\s–—-]+/).every(part => contains(text, part))}
      allowsEmptyCollection onChange={key => { if (key != null) onChange(String(key)) }}>
      {label && <Label className="picker-label">{label}</Label>}
      <Group className="picker-control picker-search-control">
        <Input className="picker-search-input" placeholder={placeholder} onFocus={event => event.currentTarget.select()} />
        <Button className="picker-search-trigger"><ChevronDown size={16} aria-hidden="true" /></Button>
      </Group>
      <Popover className="picker-popover picker-options" placement="bottom start">
        <ListBox className="picker-list" renderEmptyState={() => <div className="picker-menu-hint">No matching options</div>}>
          {renderPickerOption}
        </ListBox>
      </Popover>
    </ComboBox>
  )
}

export function MultiDropdown({ label, name, options, defaultValue, required, disabled, placeholder = 'Select one or more' }: {
  label: string; name: string; options: readonly Choice[]; defaultValue: readonly (string | number)[];
  required?: boolean; disabled?: boolean; placeholder?: string
}) {
  return (
    <Select selectionMode="multiple" className="picker-field picker-select" name={name}
      defaultValue={defaultValue.map(String)} isRequired={required} isDisabled={disabled} placeholder={placeholder}>
      <DropdownContent label={label} options={options} />
    </Select>
  )
}

function toPickerItems(options: readonly Choice[]) {
  return options.map(option => ({ ...option, id: String(option.value) }))
}

function renderPickerOption(option: Choice) {
  return <ListBoxItem className="picker-option" textValue={option.label}>
    {({ isSelected }) => <><span>{option.label}</span>{isSelected && <Check size={15} aria-hidden="true" />}</>}
  </ListBoxItem>
}

function DropdownContent({ label, options, animateSelection = false, compact = false }: {
  label?: ReactNode; options: readonly Choice[]; animateSelection?: boolean; compact?: boolean
}) {
  return (
    <>
      {label && <Label className="picker-label">{label}</Label>}
      <Button className="picker-control picker-select-button">
        <SelectValue className="picker-selection">
          {animateSelection ? ({ selectedText, isPlaceholder, defaultChildren }) => isPlaceholder ? defaultChildren
            : <span className="picker-selection-change" key={selectedText}>{defaultChildren}</span> : undefined}
        </SelectValue>
        <ChevronDown size={16} aria-hidden="true" />
      </Button>
      <Popover className={compact ? 'picker-popover picker-options picker-options--compact' : 'picker-popover picker-options'} placement="bottom start">
        <ListBox className="picker-list" items={toPickerItems(options)}>
          {renderPickerOption}
        </ListBox>
      </Popover>
      <FieldError className="picker-error" />
    </>
  )
}
