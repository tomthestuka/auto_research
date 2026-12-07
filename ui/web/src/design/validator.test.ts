// Row D: the cfworker validator behind RJSF's interface. RJSF asks it which branch of a union a value matches; these
// drive that through RJSF's own option matchers over the server's seat schema (production's payload).
import { getClosestMatchingOption, getFirstMatchingOption, type RJSFSchema } from '@rjsf/utils'
import * as f from '@/test/fixtures'
import { CfworkerValidator } from './validator'

const root = f.seatSchema as RJSFSchema
const reach = (root.$defs as Record<string, RJSFSchema>).ReachSpec
const environments = (reach.properties as Record<string, RJSFSchema>).environments.anyOf as RJSFSchema[]
const grant = ((root.properties as Record<string, RJSFSchema>).edits.properties as Record<string, RJSFSchema>).grant.anyOf as RJSFSchema[]

describe('row D — the seat form\'s validator', () => {
  test('a union value matches its own branch: "all" the string, a list the array, neither when it fits none', () => {
    const v = new CfworkerValidator()
    expect(getFirstMatchingOption(v, 'all', environments, root)).toBe(1)
    expect(getFirstMatchingOption(v, ['analysis'], environments, root)).toBe(0)
    expect(v.isValid(environments[1], 'some', root)).toBe(false)
    expect(getClosestMatchingOption(v, root, 'all', environments, 0)).toBe(1)
  })

  test('a reference into the root schema resolves: a grant matches its $ref branch, null the null branch', () => {
    const v = new CfworkerValidator()
    expect(getFirstMatchingOption(v, { spawn: ['analyst'] }, grant, root)).toBe(0)
    expect(getFirstMatchingOption(v, null, grant, root)).toBe(1)
    expect(v.isValid(grant[0], { spawn: ['analyst'] }, root)).toBe(true)
    expect(v.isValid(grant[0], { spawn: [1] }, root)).toBe(false)
    expect(v.isValid(grant[0], { spawn: ['analyst'], extra: true }, root)).toBe(false)
  })

  test('the schemas it is given are left as they were (cfworker marks the objects it reads)', () => {
    const fresh = structuredClone(root)
    const option = ((fresh.properties as Record<string, RJSFSchema>).edits.properties as Record<string, RJSFSchema>).grant.anyOf![0] as RJSFSchema
    const v = new CfworkerValidator()
    v.isValid(option, { spawn: [] }, fresh)
    v.validateFormData(f.pastTopology.seats[1], fresh)
    expect(Object.getOwnPropertyNames(fresh)).toEqual(Object.getOwnPropertyNames(root))
    expect(Object.getOwnPropertyNames(option)).toEqual(['$ref'])
  })

  test('validateFormData places an error at its property', () => {
    const v = new CfworkerValidator()
    const { errors, errorSchema } = v.validateFormData({ name: 'w', definition: 'analyst', edits: { reach: { ...f.pastTopology.seats[1].edits!.reach as object, network: 'yes' } } }, root)
    expect(errors.map((e) => e.property)).toContain('.edits.reach.network')
    expect((errorSchema as { edits?: { reach?: { network?: { __errors?: string[] } } } }).edits?.reach?.network?.__errors?.length).toBeGreaterThan(0)
    expect(v.validateFormData(f.pastTopology.seats[1], root).errors).toEqual([])
  })

  test('a member holding undefined (a cleared field) is absent, as Ajv reads it', () => {
    const v = new CfworkerValidator()
    expect(v.isValid(grant[0], { spawn: ['analyst'], max_agents: undefined }, root)).toBe(true)
    expect(v.validateFormData({ ...f.pastTopology.seats[1], brief: undefined }, root).errors).toEqual([])
  })
})
