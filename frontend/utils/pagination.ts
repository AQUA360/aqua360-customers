// L'API pagina de 50 en 50 i no accepta `page_size`: les llistes que han de sortir
// senceres (taules mestres, desplegables) demanen les pàgines una darrere l'altra.
export const fetchAllPages = async (
  getPage: (page: number) => Promise<{ results?: any[]; next?: string | null }>,
): Promise<any[]> => {
  const items: any[] = [];
  let page = 1;
  let response;
  do {
    response = await getPage(page);
    if (!response?.results) {
      throw new Error('Error estructura `results` no trobat');
    }
    items.push(...response.results);
    page += 1;
  } while (response.next);
  return items;
};
