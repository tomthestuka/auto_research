// Names for parts of the generated contract types (types/api.ts is generated and names only whole schemas).
import type { BoxSegment, PlainSegment, RunSummary, UnitUpdate } from './api'

/** One piece of a server-sent text: plain words or a value box (production's parser decided which). */
export type Segment = PlainSegment | BoxSegment
export type BoxKind = BoxSegment['kind']
export type UnitStatus = UnitUpdate['status']
export type RunState = RunSummary['state']
export type UnitKind = UnitUpdate['kind']

/** A box segment, also when its defaulted `type` was left out. */
export function isBox(segment: Segment): segment is BoxSegment {
  return segment.type === 'box' || (segment.type === undefined && 'handle' in segment && 'kind' in segment)
}
