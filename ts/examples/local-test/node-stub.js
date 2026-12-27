// Browser stand-in for node built-ins referenced (but never called) by @huggingface/hub.
const unavailable = () => { throw new Error('not available in the browser'); };
export default {};
export const createReadStream = unavailable;
export const open = unavailable;
export const stat = unavailable;
export const fileURLToPath = unavailable;
export const createHash = unavailable;
export class Readable {}
