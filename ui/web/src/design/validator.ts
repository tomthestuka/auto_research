// RJSF's `ValidatorType` over @cfworker/json-schema (main's ruling: the CSP forbids eval, so Ajv's code generation
// cannot be bundled). The seat form shows no browser validation (the server's check is the only judge); RJSF still
// needs a validator to tell which branch of an anyOf/oneOf a value matches (`isValid`), so this one is exact for
// that and plain for the rest.
import { Validator, type OutputUnit, type Schema } from '@cfworker/json-schema'
import {
  createErrorHandler, toErrorSchema, unwrapErrorHandler, validationDataMerge,
  type CustomValidator, type ErrorTransformer, type RJSFSchema, type RJSFValidationError, type UiSchema,
  type ValidationData, type ValidatorType,
} from '@rjsf/utils'

/** The base URI the root schema is registered under; a `#…` reference in a sub-schema RJSF passes is resolved
 *  against it (as RJSF's own Ajv validator does with its root prefix). */
const ROOT = 'https://rjsf.invalid/root.json'
/** The schemas are pydantic's, JSON Schema 2020-12 (`$defs`). */
const DRAFT = '2020-12' as const

/** A deep copy whose local references (`#/…`) point into the root schema: cfworker marks the schema objects it
 *  reads, so it never sees the caller's own objects. */
function rooted(node: unknown): unknown {
  if (Array.isArray(node)) return node.map(rooted)
  if (node === null || typeof node !== 'object') return node
  const out: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(node)) {
    out[key] = key === '$ref' && typeof value === 'string' && value.startsWith('#') ? ROOT + value : rooted(value)
  }
  return out
}

/** The instance as JSON reads it: an object member holding `undefined` (RJSF holds one for every cleared field) is
 *  absent, as Ajv (RJSF's own validator) treats it; cfworker refuses `undefined` anywhere. */
function defined(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(defined)
  if (value === null || typeof value !== 'object') return value
  const out: Record<string, unknown> = {}
  for (const [key, member] of Object.entries(value)) if (member !== undefined) out[key] = defined(member)
  return out
}

/** "/edits/reach/0" → ".edits.reach[0]": RJSF's property path (as Ajv's errors give it). */
function property(instanceLocation: string): string {
  const parts = instanceLocation.replace(/^#/, '').split('/').slice(1)
    .map((p) => p.replace(/~1/g, '/').replace(/~0/g, '~'))
  return parts.map((p) => (/^\d+$/.test(p) ? `[${p}]` : `.${p}`)).join('')
}

/** A JSON Schema validator for RJSF: one cfworker Validator per (root, schema) pair, built once. */
export class CfworkerValidator<T = unknown> implements ValidatorType<T, RJSFSchema> {
  private readonly cache = new WeakMap<object, WeakMap<object, Validator>>()

  private validator(schema: RJSFSchema, rootSchema?: RJSFSchema): Validator {
    const root = rootSchema ?? schema
    let perRoot = this.cache.get(root)
    if (!perRoot) this.cache.set(root, (perRoot = new WeakMap()))
    let validator = perRoot.get(schema)
    if (!validator) {
      validator = new Validator(rooted(schema) as Schema, DRAFT, false)
      validator.addSchema(structuredClone(root) as Schema, ROOT)
      perRoot.set(schema, validator)
    }
    return validator
  }

  /** The errors cfworker reports, each placed at its instance location; a schema that cannot be read throws. */
  private run(schema: RJSFSchema, formData: unknown, rootSchema?: RJSFSchema): OutputUnit[] {
    const result = this.validator(schema, rootSchema).validate(defined(formData))
    return result.valid ? [] : result.errors
  }

  isValid(schema: RJSFSchema, formData: T | undefined, rootSchema: RJSFSchema): boolean {
    // no value matches no branch (cfworker cannot read `undefined`)
    if (formData === undefined) return false
    try {
      return this.run(schema, formData, rootSchema).length === 0
    } catch (error) {
      // the interface: an unreadable schema is "not valid"; said, as RJSF's Ajv validator does, so a broken
      // reference does not pass as a value matching no branch
      console.warn('The seat form could not validate against a schema:', error)
      return false
    }
  }

  rawValidation<Result = OutputUnit>(schema: RJSFSchema, formData?: T): { errors?: Result[]; validationError?: Error } {
    try {
      return { errors: this.run(schema, formData) as Result[] }
    } catch (error) {
      return { validationError: error as Error }
    }
  }

  validateFormData(
    formData: T | undefined,
    schema: RJSFSchema,
    customValidate?: CustomValidator<T, RJSFSchema>,
    transformErrors?: ErrorTransformer<T, RJSFSchema>,
    uiSchema?: UiSchema<T, RJSFSchema>,
  ): ValidationData<T> {
    const { errors: raw = [], validationError } = this.rawValidation<OutputUnit>(schema, formData)
    let errors: RJSFValidationError[] = raw.map((e) => ({
      name: e.keyword,
      property: property(e.instanceLocation),
      message: e.error,
      schemaPath: e.keywordLocation,
      stack: `${property(e.instanceLocation)} ${e.error}`.trim(),
    }))
    if (validationError) {
      errors = [...errors, { stack: validationError.message, message: validationError.message }]
    }
    if (typeof transformErrors === 'function') errors = transformErrors(errors, uiSchema)
    let data: ValidationData<T> = { errors, errorSchema: toErrorSchema<T>(errors) }
    if (typeof customValidate === 'function') {
      const handler = customValidate(formData, createErrorHandler<T>(formData as T), uiSchema)
      data = validationDataMerge<T>(data, unwrapErrorHandler<T>(handler))
    }
    return data
  }
}

/** The one validator the seat form uses. */
export const seatValidator = new CfworkerValidator()
