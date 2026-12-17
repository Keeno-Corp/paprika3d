import { useEffect, useRef } from 'react'
import Phaser from 'phaser'

type Snapshot = { x: number; y: number; taps: number }
type Bridge = {
  describe: () => { controls: string }
  observe: () => Snapshot
  setState: (next: Partial<Snapshot>) => void
}

declare global {
  interface Window { __game?: Bridge }
}

class Play extends Phaser.Scene {
  private piece!: Phaser.GameObjects.Rectangle
  private arrows?: Phaser.Types.Input.Keyboard.CursorKeys
  private taps = 0
  private firstFrame = true

  create() {
    this.piece = this.add.rectangle(180, 320, 32, 32, 0xffcc66)
    this.taps = 0
    this.firstFrame = true
    this.arrows = this.input.keyboard?.createCursorKeys()
    this.input.on('pointerdown', ({ x, y }: Phaser.Input.Pointer) => {
      this.piece.setPosition(x, y)
      this.taps++
    })
    const bridge: Bridge = {
      describe: () => ({ controls: 'Arrow keys move; tap or click to place the marker.' }),
      observe: () => ({ x: this.piece.x, y: this.piece.y, taps: this.taps }),
      setState: ({ x = this.piece.x, y = this.piece.y, taps = this.taps }) => {
        this.piece.setPosition(x, y)
        this.taps = taps
      },
    }
    window.__game = bridge
    const clear = () => { if (window.__game === bridge) delete window.__game }
    this.events.once(Phaser.Scenes.Events.SHUTDOWN, clear)
    this.events.once(Phaser.Scenes.Events.DESTROY, clear)
  }

  update(_time: number, delta: number) {
    const move = 180 * Math.min(delta, this.firstFrame ? 1000 / 60 : 100) / 1000
    this.firstFrame = false
    const x = Number(!!this.arrows?.right.isDown) - Number(!!this.arrows?.left.isDown)
    const y = Number(!!this.arrows?.down.isDown) - Number(!!this.arrows?.up.isDown)
    this.piece.setPosition(
      Phaser.Math.Clamp(this.piece.x + x * move, 16, 344),
      Phaser.Math.Clamp(this.piece.y + y * move, 16, 624),
    )
  }
}

export default function App() {
  const host = useRef<HTMLDivElement>(null)
  useEffect(() => {
    let game: Phaser.Game | undefined
    let observer: ResizeObserver | undefined
    const mount = setTimeout(() => {
      if (!host.current) return
      game = new Phaser.Game({
        parent: host.current,
        type: Phaser.CANVAS,
        width: 360,
        height: 640,
        backgroundColor: '#15243a',
        scale: { mode: Phaser.Scale.FIT, autoCenter: Phaser.Scale.CENTER_BOTH },
        fps: { smoothStep: false },
        scene: [Play],
      })
      observer = new ResizeObserver(() => {
        if (game?.isBooted && game.scale.getParentBounds()) game.scale.refresh()
      })
      observer.observe(host.current)
    }, 0)
    return () => {
      clearTimeout(mount)
      observer?.disconnect()
      game?.destroy(true)
    }
  }, [])
  return (
    <main>
      <p>Use the arrow keys or tap the board</p>
      <div ref={host} className="game-board" aria-label="Game board" />
    </main>
  )
}
