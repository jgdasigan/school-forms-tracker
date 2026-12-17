import { useContext, useState, type Ref } from 'react'
import { parseDate, parseTime, today, type Time } from '@internationalized/date'
import { CalendarDays, Check, ChevronLeft, ChevronRight, Clock3 } from 'lucide-react'
import {
  Button, Calendar, CalendarCell, CalendarGrid, DateInput, DatePicker as AriaDatePicker, DatePickerStateContext,
  DateRangePicker as AriaDateRangePicker, DateSegment, Dialog, FieldError, Group, Heading, Label, Menu, MenuItem,
  MenuTrigger, Popover, RangeCalendar, TimeField,
} from 'react-aria-components'
import type { PickerFieldProps } from './Pickers'
import './pickers.css'

type DatePickerProps = PickerFieldProps & {
  value?: string
  defaultValue?: string
  onChange?: (value: string) => void
  triggerRef?: Ref<HTMLButtonElement>
}

function DateShortcuts({ required }: { required?: boolean }) {
  const state = useContext(DatePickerStateContext)
  return (
    <div className="picker-shortcuts">
      {!required && <Button className="picker-text-action" onPress={() => { state?.setValue(null); state?.close() }}>Clear</Button>}
      <Button className="picker-text-action" onPress={() => { state?.setValue(today('Asia/Manila')); state?.close() }}>Today</Button>
    </div>
  )
}

function PickerCalendarContent() {
  return <>
    <header>
      <Button className="picker-icon-button" slot="previous"><ChevronLeft size={17} aria-hidden="true" /></Button>
      <Heading />
      <Button className="picker-icon-button" slot="next"><ChevronRight size={17} aria-hidden="true" /></Button>
    </header>
    <CalendarGrid weekdayStyle="short">{date => <CalendarCell className="picker-day" date={date} />}</CalendarGrid>
  </>
}

export function DatePicker({ label, 'aria-label': ariaLabel, name, disabled, required, value, defaultValue, onChange, className = '', triggerRef }: DatePickerProps) {
  return (
    <AriaDatePicker className={`picker-field ${className}`} name={name} aria-label={ariaLabel}
      isRequired={required} isDisabled={disabled}
      value={value === undefined ? undefined : value ? parseDate(value) : null}
      defaultValue={defaultValue ? parseDate(defaultValue) : undefined}
      onChange={date => onChange?.(date?.toString() ?? '')}>
      {label && <Label className="picker-label">{label}</Label>}
      <Group className="picker-control picker-segment-control">
        <DateInput className="picker-segments">{segment => <DateSegment className="picker-segment" segment={segment} />}</DateInput>
        <Button className="picker-icon-button" ref={triggerRef}>
          <CalendarDays size={17} aria-hidden="true" />
        </Button>
      </Group>
      <Popover className="picker-popover picker-calendar-popover" placement="bottom start">
        <Dialog className="picker-panel" aria-label="Choose a date">
          <Calendar className="picker-calendar" firstDayOfWeek="sun">
            <PickerCalendarContent />
          </Calendar>
          <DateShortcuts required={required} />
        </Dialog>
      </Popover>
      <FieldError className="picker-error" />
    </AriaDatePicker>
  )
}

export type DateRange = { start: string; end: string }

export function DateRangePicker({ label, value, onChange }: {
  label: string; value: DateRange | null; onChange: (value: DateRange | null) => void
}) {
  return <AriaDateRangePicker className="picker-field" aria-label={label}
    value={value ? { start: parseDate(value.start), end: parseDate(value.end) } : null}
    onChange={range => onChange(range ? { start: range.start.toString(), end: range.end.toString() } : null)}>
    <Group className="picker-control picker-segment-control">
      <DateInput slot="start" className="picker-segments">{segment => <DateSegment className="picker-segment" segment={segment} />}</DateInput>
      <span aria-hidden="true">–</span>
      <DateInput slot="end" className="picker-segments">{segment => <DateSegment className="picker-segment" segment={segment} />}</DateInput>
      <Button className="picker-icon-button"><CalendarDays size={17} aria-hidden="true" /></Button>
    </Group>
    <Popover className="picker-popover picker-calendar-popover" placement="bottom end">
      <Dialog className="picker-panel" aria-label={label}>
        <RangeCalendar className="picker-calendar picker-range-calendar" firstDayOfWeek="sun">
          <PickerCalendarContent />
        </RangeCalendar>
      </Dialog>
    </Popover>
    <FieldError className="picker-error" />
  </AriaDateRangePicker>
}

const timeChoices = Array.from({ length: 48 }, (_, index) => {
  const hour = Math.floor(index / 2)
  const minutes = index % 2 ? '30' : '00'
  return {
    id: `${String(hour).padStart(2, '0')}:${minutes}`,
    label: `${hour % 12 || 12}:${minutes} ${hour < 12 ? 'AM' : 'PM'}`,
  }
})

export function TimePicker({ label, name, defaultValue, disabled, required }: PickerFieldProps & { label: string; defaultValue: string }) {
  const [value, setValue] = useState<Time | null>(() => parseTime(defaultValue))
  const slot = value?.toString().slice(0, 5)
  return (
    <TimeField className="picker-field" name={name} isDisabled={disabled} isRequired={required}
      value={value} onChange={setValue} hourCycle={12}>
      <Label className="picker-label">{label}</Label>
      <div className="picker-control picker-segment-control">
        <DateInput className="picker-segments">{segment => <DateSegment className="picker-segment" segment={segment} />}</DateInput>
        <MenuTrigger>
          <Button className="picker-icon-button" isDisabled={disabled} aria-label={`Choose ${label.toLowerCase()} time`}>
            <Clock3 size={17} aria-hidden="true" />
          </Button>
          <Popover className="picker-popover picker-time-popover" placement="bottom end">
            <p className="picker-menu-hint">Quick times · Type any minute in the field</p>
            <Menu className="picker-list" aria-label={`${label} time`} items={timeChoices}
              onAction={key => setValue(parseTime(String(key)))}>
              {option => <MenuItem className="picker-option" textValue={option.label}>
                <span>{option.label}</span>{slot === option.id && <Check size={15} aria-label="Current time selection" />}
              </MenuItem>}
            </Menu>
          </Popover>
        </MenuTrigger>
      </div>
      <FieldError className="picker-error" />
    </TimeField>
  )
}
