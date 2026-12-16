SET search_path = combus;

INSERT INTO fuel_type (code, name, unit) VALUES
  ('93',  'Gasolina 93',            '$/L'),
  ('95',  'Gasolina 95',            '$/L'),
  ('97',  'Gasolina 97',            '$/L'),
  ('DI',  'Diésel',                 '$/L'),
  ('KE',  'Kerosene',               '$/L'),
  ('GLP', 'Gas licuado',            '$/m3'),
  ('GNC', 'Gas natural comprimido', '$/m3')
ON CONFLICT (code) DO NOTHING;
