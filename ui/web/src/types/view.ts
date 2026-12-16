// Names for parts of the generated contract types (types/api.ts is generated and names only whole schemas).
import type {
  BoxSegment, CheckBody, LaunchBody, PlainSegment, ResearchRequest, RunListItem, Topology, UnitUpdate,
} from './api'

/** One piece of a server-sent text: plain words or a value box (production's parser decided which). */
export type Segment = PlainSegment | BoxSegment
export type BoxKind = BoxSegment['kind']
export type UnitStatus = UnitUpdate['status']
export type RunState = RunListItem['state']
export type UnitKind = UnitUpdate['kind']

/** A check's or launch's body as the design view builds it: the server takes `request` and `topology` as mappings
 *  (so its check answers at their JSON pointers), whose shapes are the runtime's `ResearchRequest` and `Topology`. */
type Designed<Body extends CheckBody> = Omit<Body, 'request' | 'topology'> & { request: ResearchRequest; topology: Topology }
export type DesignCheck = Designed<CheckBody>
export type DesignLaunch = Designed<LaunchBody>

/** A box segment, also when its defaulted `type` was left out. */
export function isBox(segment: Segment): segment is BoxSegment {
  return segment.type === 'box' || (segment.type === undefined && 'handle' in segment && 'kind' in segment)
}
