import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderApp } from '../test/render'

describe('DocumentPage', () => {
  it('separa salientes, citados sin documento y entrantes', async () => {
    renderApp('/documents/MC-SGG-435?norma=A')

    expect(await screen.findByRole('heading', { name: 'MC-SGG-435' })).toBeInTheDocument()
    const outgoing = await screen.findByRole('region', { name: 'Cita en REFERENCIAS' })
    const unresolved = screen.getByRole('region', { name: 'Citados sin documento' })
    const incoming = screen.getByRole('region', { name: 'Lo citan en REFERENCIAS' })

    expect(within(outgoing).getByRole('link', { name: 'ES-SGC-001' })).toHaveAttribute(
      'href',
      '/documents/ES-SGC-001?norma=A',
    )
    // Un código sin documento no tiene detalle ni norma: enlaza a su impacto.
    expect(within(unresolved).getByRole('link', { name: 'RG-SGSA-928' })).toHaveAttribute(
      'href',
      '/impact?code=RG-SGSA-928',
    )
    expect(within(incoming).getByRole('link', { name: 'PR-SGG-101' })).toBeInTheDocument()
    expect(within(incoming).queryByText('ES-SGC-001')).not.toBeInTheDocument()
  })

  it('marca las referencias a otra norma y enlaza con su norma', async () => {
    renderApp('/documents/MC-SGG-435?norma=A')

    const outgoing = await screen.findByRole('region', { name: 'Cita en REFERENCIAS' })
    expect(within(outgoing).getByRole('link', { name: 'LC-SGC-500' })).toHaveAttribute(
      'href',
      '/documents/LC-SGC-500?norma=B',
    )
    expect(within(outgoing).getByText('B')).toBeInTheDocument()
    expect(screen.getByText('Norma: A')).toBeInTheDocument()
  })

  it('lleva a la vista de documento a modificar', async () => {
    renderApp('/documents/MC-SGG-435?norma=A')

    expect(await screen.findByRole('link', { name: 'Ver documentos que cita' })).toHaveAttribute(
      'href',
      '/modify?code=MC-SGG-435&norma=A',
    )
  })

  it('muestra la evidencia de cada ocurrencia', async () => {
    const user = userEvent.setup()
    renderApp('/documents/MC-SGG-435?norma=A')

    const incoming = await screen.findByRole('region', { name: 'Lo citan en REFERENCIAS' })
    await user.click(within(incoming).getByRole('button', { name: 'Evidencia de PR-SGG-101' }))

    expect(screen.getByText('pág. 3')).toBeInTheDocument()
    expect(screen.getByText('pág. 4')).toBeInTheDocument()
    expect(screen.getByText(/Citado como: “Manual SG”/)).toBeInTheDocument()
  })

  it('separa las referencias textuales en recuadros propios', async () => {
    const user = userEvent.setup()
    renderApp('/documents/MC-SGG-435?norma=A')

    const section = await screen.findByRole('region', { name: 'Cita en REFERENCIAS' })
    const textual = screen.getByRole('region', { name: 'Menciona en el texto' })
    const mentionedBy = screen.getByRole('region', { name: 'Lo mencionan en el texto' })

    // PR-SGG-101 se menciona en el cuerpo, no en REFERENCIAS.
    expect(within(textual).getByRole('link', { name: 'PR-SGG-101' })).toBeInTheDocument()
    expect(within(section).queryByRole('link', { name: 'PR-SGG-101' })).not.toBeInTheDocument()
    expect(textual).toHaveAttribute('data-variant', 'textual')
    expect(within(textual).getByText('confianza alta')).toBeInTheDocument()
    expect(within(textual).getByText('no declarada en REFERENCIAS')).toBeInTheDocument()
    expect(within(mentionedBy).getByRole('link', { name: 'MC-SGG-435' })).toBeInTheDocument()

    // La mención de baja confianza queda aparte, plegada.
    expect(within(textual).queryByRole('link', { name: 'PO-SGS-400' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /posibles menciones/ }))
    const possible = screen.getByRole('region', { name: 'Posibles menciones' })
    expect(within(possible).getByRole('link', { name: 'PO-SGS-400' })).toBeInTheDocument()

    // Evidencia con página aproximada, sección, forma y disparador.
    await user.click(within(textual).getByRole('button', { name: 'Evidencia de PR-SGG-101' }))
    expect(within(textual).getByText('pág. 10 (aprox.)')).toBeInTheDocument()
    expect(
      within(textual).getByText(
        (_, element) =>
          element?.tagName === 'LI' &&
          Boolean(element.textContent?.startsWith('pág. 10 (aprox.) · 6 DESCRIPCIÓN · por nombre · «modificar» → §5.2')),
      ),
    ).toBeInTheDocument()

    const externals = screen.getByRole('region', { name: 'Normas externas citadas' })
    expect(within(externals).getByText('ISO 9001:2015 §7.5.3')).toBeInTheDocument()
  })

  it('pide elegir la norma si el código es documento en varias', async () => {
    const user = userEvent.setup()
    renderApp('/documents/MC-SGG-435')

    expect(await screen.findByText('El código es un documento en varias normas')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'B' }))

    expect(screen.getByTestId('location')).toHaveTextContent('/documents/MC-SGG-435?norma=B')
    expect(await screen.findByRole('region', { name: 'Cita en REFERENCIAS' })).toBeInTheDocument()
  })

  it('distingue un código citado sin documento', async () => {
    renderApp('/documents/ES-SGC-100')

    expect(await screen.findByText(/Ningún archivo tiene este código/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Análisis de impacto' })).toHaveAttribute(
      'href',
      '/impact?code=ES-SGC-100',
    )
    expect(screen.queryByRole('link', { name: 'Ver documentos que cita' })).not.toBeInTheDocument()
  })
})
