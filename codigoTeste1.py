import operator
import math
import random
import numpy as np
from deap import algorithms, base, creator, tools, gp

# Divisão protegida para evitar erro de divisão por zero durante a evolução
def protectedDiv(left, right):
    try:
        return left / right
    except ZeroDivisionError:
        return 1

# 'MAIN' é o nome do set. '1' é a quantidade de variáveis de entrada.
pset = gp.PrimitiveSet("MAIN", 1) 
pset.renameArguments(ARG0='x')

# Adicionando funções (primitivas) e sua aridade (número de argumentos esperados)
pset.addPrimitive(operator.add, 2)
pset.addPrimitive(operator.sub, 2)
pset.addPrimitive(operator.mul, 2)
pset.addPrimitive(protectedDiv, 2)

creator.create("FitnessMin", base.Fitness, weights=(-1.0,))
creator.create("Individual", gp.PrimitiveTree, fitness=creator.FitnessMin)

toolbox = base.Toolbox()
# Gera árvores com profundidade entre 1 e 2 níveis
toolbox.register("expr", gp.genHalfAndHalf, pset=pset, min_=1, max_=2)

# Mapeia a expressão para a classe do Indivíduo e cria a população
toolbox.register("individual", tools.initIterate, creator.Individual, toolbox.expr)
toolbox.register("population", tools.initRepeat, list, toolbox.individual)

# Transforma a árvore abstrata em uma função Python real executável
toolbox.register("compile", gp.compile, pset=pset)

def avaliar(individual, points):
    func = toolbox.compile(expr=individual)
    
    # Calcula o erro entre a previsão da árvore e o valor real em cada ponto
    erros = ((func(x) - (x**2 + x))**2 for x in points)
    
    return math.fsum(erros) / len(points),

# 20 pontos de teste distribuídos entre -1 e 1
pontos = np.linspace(-1, 1, 20)
toolbox.register("evaluate", avaliar, points=pontos)


toolbox.register("select", tools.selTournament, tournsize=3)
toolbox.register("mate", gp.cxOnePoint)
toolbox.register("mutate", gp.mutUniform, expr=toolbox.expr, pset=pset)

# Limita o tamanho máximo da árvore para 17 níveis
toolbox.decorate("mate", gp.staticLimit(key=operator.attrgetter("height"), max_value=17))
toolbox.decorate("mutate", gp.staticLimit(key=operator.attrgetter("height"), max_value=17))

def main():
    random.seed(42)
    pop = toolbox.population(n=300)
    hof = tools.HallOfFame(1) # Estrutura para guardar o melhor indivíduo de todos
    
    # cxpb: prob. de crossover (50%) | mutpb: prob. de mutação (10%) | ngen: gerações
    algorithms.eaSimple(pop, toolbox, cxpb=0.5, mutpb=0.1, ngen=50, 
                        halloffame=hof, verbose=True)
    
    return hof[0]

if __name__ == "__main__":
    melhor_programa = main()
    print("Fórmula encontrada pela IA:", melhor_programa)