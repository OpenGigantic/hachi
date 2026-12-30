// The app passes the reason in the address, and the page only ever shows it as text.
const problem = new URLSearchParams(location.hash.slice(1));
const output = problem.get('output');
document.getElementById('reason').textContent = problem.get('reason');
document.getElementById('output').textContent = output;
document.getElementById('details').hidden = !output;
