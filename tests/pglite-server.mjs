import net from 'node:net'
import { randomUUID } from 'node:crypto'
import { PGlite } from '@electric-sql/pglite'
import { vector } from '@electric-sql/pglite-pgvector'
import { PGLiteSocketServer } from '@electric-sql/pglite-socket'

const db = await PGlite.create({ extensions: { vector } })
const backend = new PGLiteSocketServer({ db, host: '127.0.0.1', port: 0, maxConnections: 64 })
let backendPort
backend.addEventListener('listening', (event) => { backendPort = event.detail.port })
await backend.start()

// pglite-socket 0.3.4 leaves sockets open after PostgreSQL Terminate.
// Frame the frontend stream so asyncpg's normal close completes.
const server = net.createServer((client) => {
  const namespace = randomUUID()
  let unnamedStatement = randomUUID()
  let unnamedPortal = randomUUID()
  const upstream = net.connect(backendPort, '127.0.0.1')
  let pending = Buffer.alloc(0)
  let startup = true
  client.on('data', (data) => {
    pending = Buffer.concat([pending, data])
    while (pending.length >= (startup ? 4 : 5)) {
      const length = startup ? pending.readUInt32BE(0) : pending.readUInt32BE(1) + 1
      if (pending.length < length) return
      const frame = pending.subarray(0, length)
      pending = pending.subarray(length)
      if (!startup && frame[0] === 88) {
        upstream.destroy()
        client.end()
        return
      }
      if (startup && frame.length >= 8 && frame.readUInt32BE(4) === 80877102) {
        // PostgreSQL CancelRequest: PGlite has no cancel endpoint. Closing the
        // auxiliary socket completes asyncpg's cancellation instead of hanging.
        upstream.destroy()
        client.destroy()
        return
      }
      let forwarded = frame
      if (!startup) {
        // PGlite shares prepared statements and portals across connections.
        // Namespace every protocol reference, including unnamed portals.
        const offsets = []
        if (frame[0] === 80 || frame[0] === 69) offsets.push(5)
        if (frame[0] === 66) {
          offsets.push(5, frame.indexOf(0, 5) + 1)
        }
        if (frame[0] === 68 || frame[0] === 67) offsets.push(6)
        for (const offset of offsets.reverse()) {
          const end = forwarded.indexOf(0, offset)
          const original = forwarded.subarray(offset, end).toString()
          const isPortal = frame[0] === 69 ||
            (frame[0] === 66 && offset === 5) ||
            ((frame[0] === 68 || frame[0] === 67) && frame[5] === 80)
          if (!original && frame[0] === 80) unnamedStatement = randomUUID()
          if (!original && frame[0] === 66 && isPortal) unnamedPortal = randomUUID()
          const name = original || (isPortal ? unnamedPortal : unnamedStatement)
          forwarded = Buffer.concat([
            forwarded.subarray(0, offset),
            Buffer.from(namespace + name),
            forwarded.subarray(end),
          ])
        }
        if (offsets.length) forwarded.writeUInt32BE(forwarded.length - 1, 1)
      }
      upstream.write(forwarded)
      startup = false
    }
  })
  upstream.pipe(client)
  client.on('error', () => upstream.destroy())
  client.on('close', () => upstream.destroy())
  upstream.on('error', () => client.destroy())
  upstream.on('close', () => client.destroy())
})
server.listen(0, '127.0.0.1', () => {
  console.log(`PGLiteSocketServer listening on ${JSON.stringify(server.address())}`)
})
